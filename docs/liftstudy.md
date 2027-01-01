# Paired lift studies

Treat the installed stack as a candidate. Change one lifting rule, keep the player
sample and evaluator fixed, and score every tune against the current leader.
Each round either advances that leader or records what blocked the change.
The result selects a candidate for validation. It does not change production pins.

## Collect

Use the dependency image with HVSC mounted at /hvsc. Keep all outputs under
out/ because snapshots and reports contain tune data. Use a fresh arm directory
per configuration. This example isolates table detection.

    for tables in none detected; do
        python3 -m sidlifter.hvsc_discovery /hvsc --catalog out/catalog.json \
            --sample 16 --seed 1 --folds 5 --fold 0 --jobs 8 --calls 100 \
            --stages "$tables" --out "out/$tables" || exit 1
    done
    python3 -m sidlifter.liftstudy out/none out/detected --jobs 8 \
        --replay /hvsc --calls 100 --json out/study.json

The sampler rotates across SIDId families and then variants within families.
Keep a separate fold for confirmation. After choosing a candidate, repeat
the baseline and that candidate on fold 1 without tuning on those results.
Remove --calls from discovery for the default all-calls proof. A bounded experiment only
supports claims over its recorded calls. Full snapshots require play routines.
Compact discovery runs can be rescored without full stage attribution.

For a new rule, run discovery with that stack, then append its directory
to the study command after the previous candidates. Rescore all arms under
one evaluator. Use identical worker resources and timeouts. Legacy manifests
may omit timeout and default all-calls evidence. The study rejects incomplete
runs, different content IDs, family or variant changes, incompatible scope
and conflicting recorded timeouts.

## Decide

* The JSON indexes arms from zero. Each round gives its incoming base and
  signed per-tune changes. Negative is better. Losing a lift counts as a
  regression even if another family starts lifting. Failures on both sides
  stay in the manifests. Only paired successes contribute quality deltas.
* A leader must improve at least one coordinate without worsening any.
  Coordinates include function census totals and defect classes, opacity,
  traps, overruns, unbounded accesses, unmirrored stores and unknown access.
  Gain and cost counts describe changed coordinates. They are never summed
  into a score. A large family cannot buy a regression on another player.
* Discovery sites are diagnostic. More precise provenance can expose new
  sites. Inspect changes by kind and reason, representative why chains and
  the first changed stage. A representative site need not itself be new.
  Use the arm's discovery.json and [triage](triage-tools.md) for every site.
* Against the final leader, group gains by the set of candidates achieving
  them. Intersect their regressions. A common cost is unavoidable **among
  those candidates**. One candidate provides a tradeoff hypothesis. Look for
  recurrence across independent implementations. Priorities rank same-tune
  gain/cost pairs by distinct family count and retain witness IDs. A timeout
  leaves the comparison inconclusive and contributes no gain or cost.
* Use the first differing stage and function PCs to [reduce](reduce.md) a
  witness. Design a change that removes the shared cause, rerun the same
  sample and check whether the conflict disappears. Avoid relaxing budgets
  to manufacture an improvement.

## Validate

In a clean checkout of each candidate with its dependencies, run
`sh sidlifter/studygate.sh out/ARM` before scoring. This runs the repository gate
including SID comparison, variant tests, table checks, liftcheck and readability,
plus the PRG ratchet. A successful run attaches the curated PRG sizes and
code metrics under the matching lifter stamp. Use fresh builds when changing
TABLES. Gate data must cover every arm or none, with identical metric keys.
A failed gate disqualifies that build for release. An ungated study is
exploratory. Even a passing curated gate does not verify playback of the
sampled HVSC files. Treat snapshots as trusted local inputs because the
provenance tools can load pickles.

## Resolve timeouts

Run the retry tool on the Docker host. Supply each discovery directory and
its installed stack image in study order. The common source checkout must
support all images. Use --source DIR for an alternate discovery checkout.
Keep the HVSC and checkout paths visible to the Docker daemon.

    python3 -m sidlifter.studyretry "$HVSC" --arm out/base "$BASE_IMAGE" \
        --arm out/new "$NEW_IMAGE" --out out/retries --jobs 4 --timeout 300
    python3 -m sidlifter.liftstudy out/base out/new --retries out/retries \
        --json out/matched.json

The union of timeouts is run on every stack, including any opposite successes.
Stack stamps and content IDs must match. The second command overlays each
complete retry cohort and preserves the original observations in retried.
Unresolved timeouts block promotion even when both arms time out. Compare
ordinary lift refusals separately from censored observations.

## Trace a replay failure

Use --replay ROOT --calls N to run each successful snapshot's header song
in an isolated host subprocess. The checker compares init and N play calls
against the unmodified SID, including register, value, order and call.
Only run trusted generated code. The time limit bounds execution and does
not sandbox the host. The replay record reports the first explicit trap
with its call and guard metadata, a differing write, a harness error or
success. Trap termination precludes a complete stream comparison. Any
candidate replay failure blocks advancement. The baseline is retained for
comparison even if it fails. This check covers one song under host execution,
with no claim about target compiler behavior or other calls.

In each round, stages[TARGET].edges links changed branch/target pairs and
added or removed trap guards. Each side shows the recorded decision path,
excluded bytes, closing overreads, guard IDs and table or overrun bounds
joined by exact instruction PC. Missing synthesis pickles limit this
evidence. A bound on the path is an investigation lead. Establish causation
by changing that bound alone and rerunning the pair. An indirect dispatch
trap may have no frontier edge. Start from scores[ARM][TARGET].replay.site
and run why.py on that PC.

## Stoneburner development ledger

Install requirements-dev.txt. Use a fresh private directory on a filesystem
with reliable SQLite locking. The ledger and bundles contain native evidence
including tune data. For the table experiment above, import the saved report
and inspect its replay verdict.

    dest=out/ledger
    python3 -m sidlifter.liftbundle out/study.json "$dest" --budget 4
    study=$(jq -er .study "$dest/summary.json")
    arm=$(jq -er '.arms_by_index[1]' "$dest/summary.json")
    stoneburner --db "$dest/study.sqlite" show "$study"
    stoneburner --db "$dest/study.sqlite" explain "$study" "$arm" --gate replay

The budget counts challengers, including imported comparisons. Each numbered
directory is a portable bundle. The study freezes the archive’s metric
inventory, SID hashes, family assignments, variant profiles, proof scope,
limits and retry cohort. Each family is one sampling unit. Lifter stamps
and table selection distinguish arms. Stoneburner compares each challenger
directly with arm zero and pins its reference measurements. The native
rolling leader remains in summary.json. Arm order can therefore affect
the native leader without changing direct comparisons.

* Each tune has a binary lifted outcome. A timeout is unknown and blocks
  nomination. A known refusal is a measured zero. Compare quality only
  when both lifts succeeded. Count absent sparse census classes as zero
  only within a successful lift. Curated metrics use integer units of
  1/10000 to preserve codemetrics precision.
* A replay failure quarantines a candidate even if the baseline hit the
  same trap. Unrecorded replay or missing timeout limits leave untested
  gates. Use the verdict frontier to compare complete conditional
  verdicts when the numeric frontier lacks a paired measurement.
* Use `--coordinate SID_SHA256 statements` in place of `--gate replay`
  to inspect a measured pair. Changed costs include stage and edge
  evidence when the original round directly compared these arms.
  The replay gate links to failed cases, including the baseline replay
  where present.

## Schedule a study before collecting results

Install the pinned PyPI distribution `pystoneburner` from requirements-dev.txt.
It provides the `stoneburner` command. Use one private database per campaign.
Generate the two manifests with discovery's planning mode first.

    for tables in none detected; do
        python3 -m sidlifter.hvsc_discovery /hvsc --catalog out/catalog.json \
            --sample 16 --seed 1 --folds 5 --fold 0 --calls 100 --plan \
            --stages "$tables" --out "out/design-$tables" || exit 1
    done
    base=$(python3 -m sidlifter.liftplan out/design-none/sample.json out/dev.json --calls 100 --budget 4)
    arm=$(python3 -m sidlifter.liftplan out/design-detected/sample.json)
    campaign() { stoneburner --db out/campaign.sqlite "$@"; }
    study=$(campaign register out/dev.json "$base" | jq -er .)
    jq -n --arg arm "$arm" '[{arm:$arm,source:"explore"}]' > out/proposals.json
    campaign ask "$study" out/proposals.json > out/lease.json
    token=$(jq -er .token out/lease.json) || exit 1

Run Collect above for the reserved baseline and proposal. A null lease means
no work is available. Use `ask --ttl SECONDS` for jobs longer than an hour.
The plan fixes every census class even if both arms have zero observations.
Use `liftplan.py --gates PATH` to include the baseline curated metric names
when scoring both arms with curated gates. The plan's --calls sets replay
length. Discovery records the proof scope separately.

    python3 -m sidlifter.liftbundle out/study.json out/pair --plan out/dev.json
    campaign import out/pair --token "$token"
    campaign show "$study"

For another proposal reuse the plan and database with a fresh pair directory.
For a nomination, choose a primary gain and generate a baseline manifest
with the same discovery options on fold 1 in out/holdout-design. Lock
before evaluating either arm on that fold.

    python3 -m sidlifter.liftplan out/holdout-design/sample.json out/confirm.json --calls 100 --confirmation
    campaign lock "$study" "$arm" statements out/confirm.json

Repeat Collect on fold 1 in fresh directories, writing out/holdout.json.
Stoneburner checks family separation and permits one confirmation read.

    python3 -m sidlifter.liftbundle out/holdout.json out/sealed --plan out/confirm.json
    campaign confirm out/sealed

Review any recommendation and curated build gates before explicit acceptance.
Production pin changes remain separate.

## Compare readability across families

The [word reuse study](word-study.md) freezes a cohort with exact baseline
replays and reports paired gains, regressions and mixed changes by family.

## Schedule repairs across generations

The [dispatch and I/O study](dispatch.md) applies two independent repairs
and tests their combination on the same frozen cohort.

With pystoneburner 0.5.0, inspect an imported development study before
choosing interventions. Use a fresh export of older replay reports to
include the paired case evidence. Keep the original ledger for its history.

    python3 -m sidlifter.liftrepair out/campaign.sqlite "$study" > out/losses.json
    jq '.unresolved' out/losses.json

A case is a SID digest clustered by player family. Success requires both
a lift and an exact replay. A refusal, mismatch or trap fails the case.
Resolve timeouts and evaluator errors in a matched study before scheduling
repairs. A complete Boolean population is required. Finish active leases
before requesting another repair. The ledger restores verified replay
history for the current revision. Invalid and expired attempts consume
budget but supply no replay observations.

Supply a JSON list of legal changes. Each entry names a new arm from
liftplan.py, an observed parent, an intervention and the parent's lost
SID digests it addresses. For example, given a modified stack at
out/fix-design and a specific regression in `$sid`:

    child=$(python3 -m sidlifter.liftplan out/fix-design/sample.json)
    jq -n --arg arm "$child" --arg parent "$arm" --arg sid "$sid" \
        '[{arm:$arm,parent:$parent,intervention:"dispatch",targets:[$sid]}]' > out/options.json
    python3 -m sidlifter.liftrepair out/campaign.sqlite "$study" --options out/options.json > out/next.json
    jq -e .lease out/next.json > out/fix-lease.json || exit 1

The planner reconstructs the intervention history from the current
revision and reserves one proposal through Stoneburner. Check the selected
arm and baseline before collecting out/fix.json. Keep the token private.

    python3 -m sidlifter.liftbundle out/fix.json out/fix-pair --plan out/dev.json --lease out/fix-lease.json
    campaign import out/fix-pair --token "$(jq -er .token out/fix-lease.json)"
    python3 -m sidlifter.liftrepair out/campaign.sqlite "$study" > out/history.json

The bundle records the proposal without its lease token. Stoneburner credits
a repair only if it restores a target and retains every parent success.
Review restored, unresolved and sacrificed cases in history. With no
eligible options or budget, the planner lists outstanding losses. The
ordinary metric and replay gates still decide nomination.

## Graph studies

[Graph attribution](attribution.md) groups the cost of syntax and dataflow
patterns across an archived sample. The [zero initializer](zero-study.md)
and [conditional assignment](conditional-study.md) studies use those patterns
to select printer experiments. The [production comparison](clean-readability.md)
isolates pointer reuse and conditional stores adopted in deity-informant 0.93.0. The
other experimental printer changes remain outside the production pins.
