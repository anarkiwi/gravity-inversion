# Triage

The procedure that turns a failing or drifting gate into attributed findings, fixes them, and
leaves the record the next run starts from. A finding is a symptom traced to the fact that caused
it (missing, wrong, extra, inexact or too expensive to prove) and to the stage that owns that
fact. Each step is a command; a step that still needs a person to improvise is marked **GAP** with
the tool that would replace it ([Tooling gaps](#tooling-gaps)).

Terms, layers and ownership are deity-informant's
[stack.md](https://github.com/anarkiwi/deity-informant/blob/main/docs/stack.md); existing tools
are in [diagnostics.md](diagnostics.md) and [disassembly.md](disassembly.md).

## Stages

A symptom is attributed to one stage. The owner of the stage owns the fix
(stack.md, *Placing a capability*).

| Stage | Consumes | Produces | Owner | Reference |
|---|---|---|---|---|
| S0 song set | the PSID, its songs, the variants a tune's tests declare (`VARIANTS`) | one `provenance.State` per song and variant song (`transliterate.song_states`) | gravity-inversion chooses, awhbitahl `provenance` runs init | awhbitahl [provenance](https://github.com/anarkiwi/awhbitahl/blob/main/docs/provenance.md) |
| S1 certification | the states, play, the volatile ranges | `facts.Facts` (`transliterate.play_facts`: `runfacts.certify`): `accesses`, `executed`, `edges`, `slots`, `bases`, `cells`, `fetches`, `scratch`, per state `states`, and per state a record in `certificates`. A state is proven by a cover point's certificate, by segments, or by composition, whose units are followed or closed; or it is refused (`Unproven`, `Dependent`) | awhbitahl | [facts](https://github.com/anarkiwi/awhbitahl/blob/main/docs/facts.md), [segmentation](https://github.com/anarkiwi/awhbitahl/blob/main/docs/segmentation.md), [coverage](https://github.com/anarkiwi/awhbitahl/blob/main/docs/coverage.md) |
| S2 frontier and synthetic facts | S1's facts, S3's bounds of them (`cells.synth_bounds`) | `synth.Synthesized` (`transliterate.play_synthetic`): `facts`, `sides` (closed, unreachable, unread, open), `runs`, `time`; the lift's paths `synth.join`, and the synthetic stores the join leaves out | cloudchaymber `frontier`, awhbitahl `synth` | [synth](https://github.com/anarkiwi/awhbitahl/blob/main/docs/synth.md) |
| S3 memory model | S1's facts (never S2's), the images, the code's index ranges, a declared layout (`TABLES=PATH`) | `extents.Layout` (objects, each end with its proof, overrun entries by kind, disagreements, contradictions), `cells.Cells` (scalars, structs, `why`, mirrors) | darc-cyty | [extents](https://github.com/anarkiwi/darc-cyty/blob/main/docs/extents.md), [cells](https://github.com/anarkiwi/darc-cyty/blob/main/docs/cells.md) |
| S4 lift | S1's facts as proof, S2's join as paths, S3's model | the `.c`, a `.h` per state, `info` | deity-informant (`wholeprog`, `cgen`) | [certified](https://github.com/anarkiwi/deity-informant/blob/main/docs/certified.md), [cgen](https://github.com/anarkiwi/deity-informant/blob/main/docs/cgen.md) |
| S5 reduction | S4's C | the C as printed, the census | wayward-eagle, applied inside S4 | [census](https://github.com/anarkiwi/wayward-eagle/blob/main/docs/census.md) |
| S6 build and gates | the C, the headers, `c64/driver.c` | `build/gen.prg`, the gate's verdicts | gravity-inversion, virtuous-cycles, llvm-mos | [readability.md](readability.md), `tools/gate.sh` |

The stack a run used is `out/gate-lifter.log` (`tools/lifterstamp.py`): each lifting package's
version and source digest. Two runs are comparable only by their stamps.

## Symptoms

| Class | Observable | Causes, by stage |
|---|---|---|
| Y1 unbounded access, unmirrored store, liftcheck failure | `make -C tunes/<tune> liftcheck`: a nonzero `unbounded/checked`, `unbounded/no set` or `unmirrored stores`; `orbit VIOLATED`; `overruns on original` not `OK` | S1 an access with no slot or base (`slots_open`); S3 a short extent, a missing overrun entry or mirror; S4 a static bound used where a fact exists |
| Y2 output differs | `make check` or `make test`: `MISMATCH frame F write W` (`tools/sidtrace.py`), a tune's failing variant test (emomyst's `test_variant_generated[<variant>]`) | S0 a state missing from the set; S1 a fact that is not exact; S2 a synthetic fact shaping more than paths; S3 a wrong extent or mirror; S4 a fact lowered wrongly; S5 a rewrite that changes behaviour |
| Y3 table extent, overrun entry or mirror wrong | `tools/tabletruth.py score`: a verdict other than `exact`, an overrun `false`, `missed` or `wrong`; `tests/test_tabletruth.py`; `tools/gate.sh`'s `tablecompare` step | S1 an access reaching too far or not far enough; S3 the end's proof; S0 a song that reads further is not in the set |
| Y4 a variable or self-modified operand that should be constant (or the reverse) | none directly: it surfaces as Y5 or Y6; `tools/residue.py <tune> --cells` lists the promoted instruction bytes | S1 or S2 a store fact to the byte; S2 a synthetic state varying a byte no certified store writes; S4 a store lowered from the instruction, not from the facts |
| Y5 readability over budget | `make readability AGAINST=origin/main`: `<tune>:<class>` over its budget (`cognitive-complexity`, `copy-variable`, `dead-store`, `opacity`, `status-call`, `size`, `goto`, `edge-copy`, `locals`, ...) | any of Y3, Y4; S2 a side left open (a deopt) or closed from a state no run reaches (code no song runs); S4 structuring; S5 a rewrite that no longer applies |
| Y6 PRG over budget | `make prg AGAINST=origin/main`: `<tune>` over `budgets/prg.json` | as Y5; S4 checks, access helpers and regions in place of variables |
| Y7 certification or lift not finishing in seconds | no gate: the `certify` progress bar, `pytest --durations`, the phase times `tools/transliterate.py` prints | S1 a route tried in the wrong order, work repeated, a proof found and discarded; S2 a side tried from too many situations; S4 a phase scaling with a wrong fact |
| Y8 refusal | `runfacts.Unproven` from the lift; `tools/proofsurvey.py one PSID`: `no cover point`, `dependent on input`, `verify: ...`, `certify: ...` | S0 the machine or start state; S1 no cut every call reaches alike, entry registers that differ between runs of a segment, an input steering more than hardware writes |
| Y9 hidden regression | a value worse than the previous run's and still under its budget | a budget with slack: any cause of Y5 to Y7 |
| Y10 process hygiene | CI red on main; a documented tool or option that does not exist; a tool no document lists; a non-empty `budgets/readability.accepted.json` on main; a configured check no CI step runs | the loop itself ([Hygiene](#hygiene)) |

## Attribution paths

Each path narrows symptom → lifted construct → facts → stage and route → start state or song.
Run from the repository root with the lifter installed (`docker run --rm -v "$PWD:/src" -w /src
gravity-inversion-deps ...`, as CI does). `PSID` is the tune's (`make -C tunes/<tune> psid`).
Every tool below certifies and lifts its whole target for itself: a path is run on a cut-down
reproduction ([Reproduction](#reproduction)), and where only a whole tune shows the symptom that
is a finding ([Fixture gaps](#fixture-gaps)).

### Y1 unbounded access, unmirrored store, liftcheck failure

1. `make -C tunes/<tune> liftcheck`. It leaves `build/liftcheck/unbounded.json` (`[pc, why,
   object]` per access), `extents.json`, `bounds.json`, `overruns.json` and `build/liftcheck.json`.
2. Construct: `unbounded.json` names the instruction. An unmirrored store:
   `python3 tools/mirrors.py PSID` (clamped sites, each store's mirror, the stores left without).
   An orbit violation names its PCs (`VIOLATED accesses ... arms ...`).
3. Facts: the instruction's addresses are `facts.accesses[(pc, store)]`, its bases
   `facts.bases[(pc, store, i)]`; an instruction in the state's record's `slots_open` has neither.
   **GAP G2**: no command prints them; a person calls `transliterate.play_facts` in a REPL.
4. Stage: the object and its end are in `extents.json` (`objects[].proof`, `begin`, `overruns`,
   `entries`), the code's view in `disagreements`. No object holding a certified address is
   S3; no address set at all is S1; a set the lift did not use is S4. **GAP G3**: the rule that
   left the access unbounded is not reported with the facts it read.
5. State: `facts.states[i]` holds each state's own accesses. **GAP G2** for which state alone
   gives the address.

### Y2 output differs

1. `make -C tunes/<tune> check-gen` (`tools/sidtrace.py PSID build/gen.prg` with the tune's
   `CHECK_ARGS`) prints the first differing frame and write of each song. For a variant:
   `python3 -m pytest tunes/<tune>/tests -k <variant>`.
   **GAP G1**: a variant exists only inside its test; nothing writes its PSID or lift to disk.
2. Rule out the overrun rule: `--overruns build/gen/overruns.json --song-data
   build/gen/song_data.json` reports `OVERRUN` sites apart from the comparison.
3. Construct: the write's register, the address read last and the original's pc are
   `sidtrace.trace_psid(..., detail=True)` records. **GAP G4**: no command maps that pc to the
   C statement, or lists the first call's differing memory for a curated lift
   (`tools/calldiff.py` does it for songs of the corpus pipeline).
4. Facts: `python3 tools/accbisect.py PSID <CHECK_ARGS>` halves the certified access sites
   left out of the native lift to the fewest whose use breaks the replay. It bisects accesses
   only: an edge, executed pc, cell or fetch is **GAP G6**, as is "the lift matched with the
   previous stack".
5. Stage: with the fact in hand, [Owner of a fact](#owner-of-a-fact).

### Y3 table extent, overrun entry or mirror wrong

1. `python3 tools/tabletruth.py score <tune>`: each table's verdict against
   `tunes/<tune>/tables.json` and each overrun's ([validation.md](validation.md#table-oracle-of-the-curated-tunes)).
2. `python3 tools/tablecompare.py <tune> --modes detected,oracle`: what the wrong layout costs
   in liftcheck's measures and the census.
3. Construct to rule: `build/liftcheck/extents.json` gives each object's `proof` (`anchor`,
   `range`, `flow`, `executed`, `written`, `parallel`) with its address and detail, its
   `begin`, `joined` tables, sites and overrun entries by kind; `mirrors` each decided mirror.
4. Facts: an end by `flow` or an overrun entry rests on the indexes the certified runs take at
   the object's sites. **GAP G3**: the layout names the site, not the accesses or the state
   that set the end; **GAP G2** for the state.
5. A table the truth holds and no site indexes is S0: no song of the set reads it.

### Y4 variable or constant

1. `python3 tools/residue.py <tune> --cells`: each promoted instruction byte, its variable and
   role. `info["fixed"]` lists the constant bytes, `info["state"]["vars"]` each variable's
   address, `info["state"][...]["bytes"]` the bytes left in a region by reason,
   `info["provenance"]["cells"]` the code cells. `info` is
   `transliterate.transliterate(psid, header)[2]`; no command writes it whole (**GAP G1**).
2. **GAP G5**: no command answers for one address which of these it is. **GAP G3, G4**: none
   names the store that made it variable. **GAP G2**: nor whether that store is certified or
   synthetic, joined or left out.

### Y5 readability over budget

1. `python3 tools/readability.py <tune> --report`: each key's value against its budget.
2. Sites: `wayward-eagle census --json -I out/readability -I c64 out/readability/<tune>.c`
   (`(class, function, line, detail)` per site); complexity by function and construct:
   `python3 tools/fcomplex.py out/readability/<tune>.c --top 10`.
3. Function to code: `info["provenance"]["functions"][name]["pcs"]`, `gotos` (`[from, to]`),
   `conditions`, `loops`, `switches`, `reduced`; a function's structuring graph:
   `python3 tools/cgengraph.py PSID --pc 0xPC [--ops]`. **GAP G4**: provenance is per
   function and by pc; a census site is a line. Nothing joins them.
4. Cause: a deopt in the function is `info["trap_info"][k]` (`kind`, `pc`, `from`, `guards`);
   an `unrun` one is a frontier side, whose outcome and reason are S2's
   (`synth.report(got)["sides"]`, or awhbitahl's `tools/synth_report.py` on a saved song set).
   **GAP G1**: nothing saves the song set; **GAP G2**: a closed side's run is not listed with
   the state it started from and the bytes it changed against what certified runs store.
5. Against the last run that passed: **GAP G6**.

### Y6 PRG over budget

1. `make prg`; `python3 tools/prgsize.py`.
2. `python3 tools/owners.py <tune> --json`: each `.text` byte to an original instruction's
   class or an artifact ([sizes.md](sizes.md#byte-ownership)). `python3 tools/ablate.py
   tunes/<tune>`: bytes by mechanism ([ablate.md](ablate.md)). `python3 tools/costs.py
   tunes/<tune>/build/gen/<tune>_play.c -I tunes/<tune>/build/gen -I c64 --sites`: the K1 to K6
   constructs by line ([costs.md](costs.md)).
3. From an artifact (a check, an access helper, a region) to the fact behind it: as Y4 and Y5,
   **GAP G3, G4, G6**.

### Y7 not finishing in seconds

1. Which stage: `python3 tools/transliterate.py PSID OUT --header t.h` prints the lift's
   `info["times"]` (`lift`, `mlir`, `layout`, `structure`, `print`); `info["phase_times"]`
   splits the native lift. Certification shows only as a progress bar; a variant's whole lift
   as its test's duration (`python3 -m pytest tunes/<tune>/tests --durations=0`).
2. S1: `python3 tools/benchstates.py PSID --out out/bench`, then in an awhbitahl checkout at
   the pinned version `python tools/learn_bench.py out/bench/<stem>.pkl --certify --stages`
   (certify, verify, valued of the first state), `tools/compose_compare.py` (the composed
   route beside the others), `tools/orbitfeed.py` (which feed locations set the orbit's length).
   **GAP G7**: the routes `certify` tried, in order, each one's outcome, calls, situations and
   seconds, and the work run more than once, are not recorded. **GAP G1**: `benchstates.py`
   takes PSID files, so not a variant.
3. S2: `Synthesized.time` and each `Side.time`, per phase (`synth_report.py`).
4. S4: deity-informant's `python tools/liftime.py GI_TREE <tune> [--pyspy DIR]`: seconds and
   calls per phase.
5. No budget holds any of these (**GAP G7**).

### Y8 refusal

1. `python3 tools/proofsurvey.py one PSID`: the stage reached, `outcome`, `detail`, and for
   `dependent on input` each read site.
2. `no cover point`: awhbitahl's `tools/cover_compare.py STATE --pc ENTRY --orbit CALLS` and
   `tools/cover_segments.py STATE` on the state's RAM. **GAP G1**: nothing writes a start
   state as a RAM dump.
3. A refusal inside composition (no cut, registers, stack, links) is the exception's text
   alone. **GAP G7**: each route's refusal is not kept once a later route is tried.

### Owner of a fact

With a fact and its provenance (**GAP G2**), the stage is decided in this order:

1. A fact that should exist and no origin gives: S0 where only a song outside the set makes it;
   S1 where the state's record leaves it open (`slots_open`, `cells_open`, `fetches_open`); S2
   where its code is a side left `open` or `unread`.
2. A fact no call of play makes: S1, and its certificate's claim is not exact (**GAP G8**).
3. A fact that is synthetic only and shaped anything but paths, copies and folding: S2 if the
   join let it through, S4 if the lift read it from the instruction.
4. A fact that is certified and right, and the memory model contradicts it: S3.
5. Facts and model right and the C not: S4, or S5 where the unreduced C is right
   (`python3 tools/flowcmp.py OUT <tune>`).

## Tooling gaps

| Gap | Question | Owner | Paths it closes | On a reduced tune |
|---|---|---|---|---|
| G1 stage snapshot | What did each stage produce for this tune or variant on this stack? | gravity-inversion | all: each stage's product on disk for a fixture, variant or tune, as input to every other tool | needed as before; its files are small |
| G2 fact provenance | Which state, route, synthetic run and join decision gives this fact, and what does this origin alone give? | awhbitahl | Y1 to Y5, Y8 | remains: the origins are not recorded at any size |
| G3 memory decisions | Which facts set this extent's end, this overrun entry, this cell's class, this mirror? | darc-cyty | Y1, Y3, Y4, Y6 | remains; a short layout can be read whole |
| G4 construct provenance | Which instructions and facts made this C variable, check, deopt, goto, line? | deity-informant | Y2, Y4, Y5, Y6 | remains; a few functions can be read whole |
| G5 why | Why is this address, pc or line what it is, and which fact would have to exist or not for it to be X? | gravity-inversion | Y4 in one command; the last step of Y1, Y3, Y5, Y6 | remains |
| G6 stage diff | Between two stacks or options, which facts changed, at which stage first, which copies stopped folding, which function's readability moved, and which fact explains each? | awhbitahl (fact diff), gravity-inversion (chain) | Y2, Y5, Y6, Y9 | cheap by hand: the folds and functions of a few hundred bytes are compared by reading two lifts; the tool still removes the reading |
| G7 cost record and budget | Per stage, route, pass and state: seconds, calls, situations, and work repeated or discarded? | awhbitahl, deity-informant (records), gravity-inversion (budget) | Y7, Y8 | remains: the counts are not recorded at any size |
| G8 exactness evidence | Is each certificate's fact set exact, an upper bound or sampled, and by what check? | awhbitahl | Y2, Y3, rule 2 of *Owner of a fact* | cheap: the reducer minimises the calls to the whole state's repeat, so the plain orbit is played and compared (`tools/cover_compare.py --orbit`) |
| G9 triage report | All of the above for a fixture, variant or tune, ranked, against the previous run | gravity-inversion | the loop | remains |
| G10 ask | Does this `.sid` on this stack show this one thing? Answered by exit code | gravity-inversion | every interestingness test | it is what makes a reduction possible |
| G11 fixture from a reduced tune | A tune-free synthetic fixture that shows what a reduced tune shows | gravity-inversion emits, the owner's repository keeps | [Fixture gaps](#fixture-gaps) | it starts from one |

Records are JSON, addresses integers, one record per line where a file holds many. A tool in a
dependency is specified here and built there (stack.md, *Tools follow capability*); the
gravity-inversion tools only compose them.

### G1 stage snapshot

`tools/stages.py TARGET... --out DIR [--no-synth] [--tables T]`, `TARGET` a tune or
`<tune>:<variant>`. Runs S0 to S5 once and writes under `DIR/<target>/`:

| File | Content |
|---|---|
| `stamp.json` | `lifterstamp`'s identity, the options, the host's CPU count |
| `states/<label>.ram`, `states.json` | each start state's 64 KiB, and `{label, song, variant, digest, io}` per state |
| `songset.pkl`, `bench.pkl` | the song set as awhbitahl's `tools/synth_report.py` and `tools/learn_bench.py` read it |
| `facts.json` | the song facts, field by field, sets as sorted lists |
| `synth.json` | `synth.report`, each run's `(side, source, call, regs, changed)`, the joined facts, the stores the join left out |
| `layout.json`, `cells.json` | `Layout`'s and `Cells.json()` |
| `info.json`, `<target>.c`, `<target>.h` | the lift's `info`, the C with `#line` markers and without |
| `cost.json` | G7's records |

Builds on `transliterate.song_states`, `play_facts`, `play_synthetic`, `benchstates.doc`,
`liftcheck.lift`; each tune's `VARIANTS` moves from its tests to a module `stages.py` and the
tests both import. `liftcheck`, `residue`, `mirrors`, `readability`, `ledger` and `tablecompare`
take `--stages DIR` in place of lifting. Test: for each curated tune `facts.json` read back
equals `play_facts` field for field, the C equals `transliterate`'s, and a tool given
`--stages` prints what it prints without. A snapshot is an input to attribution, never a
result reused in place of a gate's own run.

### G2 fact provenance

Library: `Facts.sources`, kept where facts are joined (`runfacts.certify`, `facts.union`,
`Synthesized.facts`, `synth.join`): `{kind: {element: frozenset of origin index}}` over a tuple
`origins`. CLI, in awhbitahl: `tools/facts_where.py SONGSET.pkl (--pc PC | --addr A | --edge A:B | --origin
N [--sole]) [--json]`. One record per element, both shapes of origin shown:

    {"kind": "executed|edge|access|slot|base|cell|fetch|scratch",
     "element": {"pc": 6752, "store": true, "addr": 4617, "value": null, "to": null},
     "origins": [
       {"origin": "song", "state": "0", "form": "certificate|segmented|composed",
        "closed": false, "calls": 8084},
       {"origin": "synthetic", "side": [4642, 4644], "source": "0", "call": 17, "round": 1,
        "regs": [0, 0, 48],
        "changed": [{"loc": 4497, "mask": 255, "value": 0, "kind": "stored|init-only|song data",
                     "stores": [{"pc": 4593, "origin": "song|synthetic|none"}]}]}],
     "joined": true,
     "left_out": null,
     "exact": "exact|upper-bound|sampled"}

`left_out` is `"unproven store"` for a synthetic store the join drops. `changed[].stores` are the
stores that make the byte variable to synth, each with its own origin: a byte whose every store
is `none` or synthetic is varied without a certified store. `--origin N --sole` lists the
elements only that origin gives.

Builds on `Facts.states`, `state_slots`, `state_bases`, `certificates`, `Synthesized.provenance`,
`Synthesized.runs`, `Side.why`, `synthdomain.domain`. Today `executed`, `edges`, `cells`,
`fetches` and `scratch` are joined over the states before they are returned, and the join
returns a plain `Facts`. Test: a two-state fixture where each state alone gives one access and
one edge; on every curated song set the union of each kind over the origins equals the field
(nothing unsourced, nothing invented); a fixture with a store only a synthetic run makes
reports its pc `joined` and its store `left_out`; a synthetic run changing a byte no certified
instruction stores reports `stores[].origin` without `song`.

### G3 memory decisions

Library, in darc-cyty: `Layout.because(addr)` and `Cells.because(addr)`.

    {"addr": 4617, "object": [4132, 4153],
     "class": "scalar|field|view|unread|fixed|song data|code|overrun entry",
     "why": "<Cells.WHY reason or the extent's proof kind>",
     "by": [{"pc": 6752, "store": true, "addrs": [4617], "role": "store|load|view read|index"}],
     "end": {"kind": "anchor|range|flow|executed|written|parallel", "at": 4153,
             "by": [{"pc": 5453, "store": false, "addrs": [4152]}]},
     "mirror": {"store": 6752, "view": 5453, "first": 4617, "always": true}}

`by` are fact keys (`(pc, store)` and the addresses that decided), which G2 resolves to
origins. Builds on the proofs `extents` already records per end, `Cells.why`, `Cells.json()`,
`Layout.disagreements`. Test: on each curated tune, removing the `by` accesses from the facts
changes the decision and removing any other access of the object does not; every byte of
`tunes/<tune>/tables.json` gets a record.

### G4 construct provenance

Library, in deity-informant: `info["provenance"]` gains `variables`, `checks`, `deopts` and `lines`.

    {"construct": "variable|region byte|check|deopt|goto|mirror|switch|copy",
     "c": "S_208", "function": "f_1210", "lines": [412, 415], "pcs": [4618],
     "addrs": [4619],
     "rule": "<the lift's reason: info['state'] reason, trap_info kind, structure cause>",
     "from": "facts|instruction|static",
     "facts": [{"kind": "access", "pc": 4618, "store": false}]}

`from` is `instruction` where the lift lowered an access from the instruction's operand
because no fact gave it, `static` where a static bound decided: both are findings by
themselves (stack.md, *Lifting*). `lines` are in the single-text C the census reads. Builds on
`info["provenance"]`, `info["state"]`, `info["trap_info"]`, `info["unbounded"]`,
`info["emission"]`, the `#line` markers. Test: every census site's line of the curated tunes
falls in exactly one function record and every variable of `info["state"]["vars"]` has a
record; a fixture whose facts hold an executed store with no access reports `from:
instruction`.

### G5 why

`tools/why.py TARGET (--addr A | --pc PC | --line N | --name C) [--expect X] [--stages DIR]`,
`X` one of `constant`, `variable`, `table:LO-HI`, `mirror`, `no-mirror`, `code`, `no-deopt`.
Composes G1 to G4 and prints one record: G4's construct, G3's decision, G2's origins of each
fact in `by` and `facts`, and with `--expect` the verdict:

    {"target": "emomyst", "addr": 4617, "is": "region byte", "expected": "constant",
     "blocking": [{"fact": {...G2 record...}, "must": "not exist|exist", "stage": "S2|S4"}],
     "owner": "awhbitahl|darc-cyty|deity-informant|gravity-inversion"}

`stage` and `owner` follow [Owner of a fact](#owner-of-a-fact). Test: for each curated tune,
each byte of `info["fixed"]` with `--expect constant` has no `blocking`, each promoted cell
has one whose removal from the facts makes a re-lift hold it constant.

### G6 stage diff

Library: `awhbitahl.facts.diff(a, b)` (`{kind: {"added": [...], "removed": [...]}}` of
elements). CLI: `tools/stagediff.py DIR_A DIR_B [TARGET...] [--json]` over two G1 snapshots,
each written by its own install; it imports neither stack.

    {"target": "emomyst", "stamps": [{...}, {...}], "first": "S2",
     "stages": {"S1": {"accesses": {"added": 0, "removed": 0}, ...},
                "S2": {"joined": {"accesses": {"removed": [{...G2 record...}]}},
                       "sides": [{"side": [4642, 4644], "from": "open", "to": "closed"}]},
                "S3": {"objects": [], "cells": [], "mirrors": []},
                "S4": {"constructs": [{"addr": 4617, "from": "fixed", "to": "region byte"}]}},
     "metrics": [{"key": "emomyst:copy-variable", "from": 5, "to": 9,
                  "explained": [{"construct": {...G4 record...}, "facts": [...]}],
                  "unexplained": 0}]}

A metric's sites in B and not in A (census sites matched by function and detail, PRG bytes by
`owners`) are each given the changed constructs in their function and those constructs' changed
facts; `unexplained` counts sites with none. Builds on awhbitahl's `tools/facts_compare.py
--dump/--against`, deity-informant's `tools/liftref.py diff`, `tools/gi_keys.py`,
`tools/tablecompare.py`, `tools/owners.py`. Test: two snapshots of one stack differ in nothing;
a snapshot with `--no-synth` against one with gives `first: S2` and `unexplained: 0` on every
curated tune; a fixture stack that drops one access names it.

Two sections of the record answer what a whole-tune lift is otherwise needed for:

    "folds": [{"class": "<entry pcs of the copies>", "from": "folded", "to": "apart",
               "copies": [{"entry": 5453, "only": {"executed": [5490], "edges": [[5488, 5490]],
                           "sides": [{"side": [5488, 5490], "outcome": "closed"}]},
                           "facts": ["<G2 records: the song state or synthetic run giving each>"]}]}],
    "functions": [{"function": "f_154d", "pcs": [5453, 5600],
                   "keys": {"cognitive-complexity": [38, 75], "copy-variable": [0, 2]},
                   "constructs": ["<G4 records changed in these pcs>"]}]

`folds` lists, per class of copies (`info["provenance"]["functions"][..]["copies"]`,
`info["structure"]["folded"]`), the nodes, edges and sides one copy has and its siblings lack
in each lift, each with the fact that introduced it. `functions` is the census and `fcomplex`
per function in each lift, functions matched by their pcs, not their C names. Tests: the
fixture of copies with unequal synthetic coverage ([Fixture gaps](#fixture-gaps), F5) reports
the one copy and the one run; a lift against itself reports neither section.

### G7 cost record and budget

awhbitahl: each state's record in `certificates` gains `cost`; `Synthesized.time` gains counts.
deity-informant: `info["times"]` and `info["phase_times"]` gain calls. gravity-inversion:
`tools/stagecost.py DIR` prints `{key: value}` for a virtuous-cycles `command` metric `cost`
held by `budgets/cost.json`.

    {"target": "emomyst:tempo_fx", "state": "0", "stage": "S1",
     "attempts": [{"route": "cover point|segments|composition|closure", "order": 1,
                   "outcome": "proved|refused: <why>|abandoned", "used": false,
                   "seconds": 1.9, "calls": 8084, "situations": 0,
                   "repeated": {"situations": 0, "calls": 0}}],
     "passes": {"verify": {"seconds": 0.4, "calls": 8084}, "valued": {...}}}

`repeated` counts runs of a situation or call already run for the same state digest; an attempt
`proved` with `used: false` is a discarded proof. The budget holds counts only, each exact:
`<target>:<stage>:calls`, `:situations`, `:units_closed`, `:passes` (passes over a prefix),
`:repeated` and `:discarded` (budget 0 for the last two). Counts are deterministic, independent
of the host's load and assertable in tests; `seconds` is recorded and never budgeted. Work
that is repeated is removed where it is run, not stored for reuse. Builds on
`compose`'s `seconds` clock, `synth.PHASES`, `tools/learn_bench.py --stages`,
`info["times"]`, `tools/liftime.py`, `tools/proofsurvey.py`'s per-stage `seconds` and `cpu`.
Test: counts are equal across two runs of one stack; a fixture driver that composes one
situation twice reports `repeated: 1`; `virtuous-cycles -m cost check` fails with a route's
order reversed.

### G8 exactness evidence

Each state's record in `certificates` gains `exact`:

    {"claim": "exact|upper-bound|sampled",
     "by": "determinism|verified transitions|sandwich|prefix replay",
     "checked": {"prefix_calls": 100000, "closure_states": 312, "met_states": 0},
     "only_claimed": {"accesses": 0, "edges": 0, "cells": 0, "fetches": 0}}

`only_claimed` counts the elements the claim holds that the bounded replay did not make; a
closed unit is `exact` only by a check that its facts equal the facts of the played prefix
(`sandwich`), else `upper-bound`. G2 copies `claim` to each element. darc-cyty and
deity-informant treat an `upper-bound` access as S1's finding wherever it alone decides an
extent, a cell's class or a path. Builds on `certificate.verify`, `compose.verify_transitions`,
`PREFIX`, `tools/cover_compare.py --orbit`, `tools/compose_compare.py`, `tools/songchecks.py`
(check A, on generated songs). Test: a fixture whose closure reaches states play never meets
and whose facts differ there reports `upper-bound` with the elements; one whose facts are equal
reports `exact` by `sandwich`.

### G9 triage report

`tools/triage.py run [TUNE...] --out out/triage/RUN [--previous triage/open.json]` and
`tools/triage.py check`. `run` writes G1's snapshot, the gate's measures, G7's costs, G8's
claims, G6 against the previous run's snapshot where its stamp differs, and one finding
([The loop](#the-loop)) per symptom with G5's attribution; `check` fails where
`triage/open.json` lists a finding that no longer fires or omits one that does. Builds on
`tools/gate.sh`, `virtuous-cycles report --json`, `tools/liftcheck.py --json`,
`tools/tablecompare.py --json`. Test: on a clean tree `run` writes no finding and `check`
passes; with a fixture lifter that turns one constant into a variable, one finding with owner
and `blocking` fact.

### G10 ask

`tools/ask.py SID QUESTION [--stack CMD]`: lifts `SID` as `tools/transliterate.py` does and
exits 0 where the answer is yes, 1 where no, 2 where the question could not be asked (so a
candidate that breaks the lift for another reason is not kept). `--stack CMD` runs the same
question under another install (`docker run ... IMAGE`), and `A != B` compares two.

| Question | Yes where |
|---|---|
| `unbounded[>=N]`, `unmirrored[>=N]` | `info["unbounded"]`, `info["unmirrored"]` hold that many |
| `mismatch[:CALLS]` | the lift's replay differs from the original within `CALLS` play calls |
| `constant:ADDR`, `variable:ADDR`, `cell:ADDR` | the byte's class (`info["fixed"]`, `info["state"]`, G5) |
| `extent:ADDR=LO-HI`, `mirror:PC`, `overrun:PC` | the object holding `ADDR` has that extent; the store has a mirror; the site is clamped |
| `census:CLASS>=N[@PC]`, `complexity>=N[@PC]`, `prg>=N` | the census class or complexity, of the whole C or of the function holding `PC`; the PRG's bytes |
| `folded:PC`, `deopt:PC`, `goto:FROM-TO` | the copies holding `PC` are one function; a deopt or goto of those pcs is printed |
| `fact:KIND:PC[:ADDR][@song\|synthetic]`, `left-out:PC` | the facts hold the element, from that origin (G2); the join left the store out |
| `side:BRANCH-TARGET=OUTCOME` | synth's outcome of the side |
| `form:STATE=FORM`, `count:KEY>=N` | the state's certificate form; a G7 count |
| `refused[:REASON]` | certification raises `Unproven` with that reason |

`unbounded`, `unmirrored`, `mismatch`, `constant`, `variable`, `census`, `complexity`, `prg`,
`deopt`, `goto`, `side` and `refused` read what the stack gives today; the others wait on G2,
G3, G4 and G7. Builds on `transliterate.transliterate`, `liftcheck.lift` and `measure`,
`sidtrace.compare`, `wayward-eagle census --json`, `fcomplex.score`. Test: on a fuzz player each
question answers as its `info` says and its negation the opposite; a `.sid` whose init does
not return exits 2.

### G11 fixture from a reduced tune

A reduced tune is still the tune's code and data: it is kept in `out/` and never committed, so
it cannot be a regression test. `tools/reduce.py --fixture OUT.asm` (planned with the reducer's
code slicing) would emit ACME source that jennings assembles, holding only what the finding's
facts name: the instructions on the paths between the finding's stores, loads and branches,
re-emitted at fresh addresses with fresh operand values and tables filled by rule (a ramp, a
constant), and a start state written by a generated init. It takes: the code slicing pass; G2
and G4 to say which instructions and accesses the symptom rests on; a check that the fixture
passes the finding's interestingness test and that the test fails once the fix is in; and a
check that no run of its bytes longer than an instruction's is a run of the tune's image.
Until then a fixture is written by hand from the reduced tune's listing
(`tools/disasm.py`). Test: from a reduced fuzz player the emitted source assembles, passes the
test, and shares no such run with its source.

## Fixture gaps

A fixture is committed and tune-free; a reduced tune ([Reproduction](#reproduction)) is neither,
and replaces no fixture. Each symptom class names the smallest reproduction that shows it. Where none exists the class
can only be diagnosed on a whole tune, which [Reproduction](#reproduction) forbids: the fixture
is then the first thing to build. A fixture lives with the code it pins (stack.md, *Tools
follow capability*) and runs in that repository's tests.

| Fixture | Pins | Symptoms | Owner | State |
|---|---|---|---|---|
| F1 a table read past its extent into song data, into unchanging code and into a stored byte | extents, overrun entries by kind, the mirror | Y1, Y3 | darc-cyty, replayed in deity-informant | to confirm against their tests; none in this repository below a whole tune |
| F2 one player image with two song states, one of which alone reads further and takes a branch | per-state facts and their union, headers that differ, `.c` that does not | Y2, Y3 | gravity-inversion (`tools/gensongs.py`, `tools/fuzzplayer.py`) | generated songs and fuzz players exist; none is declared the reproduction of a class |
| F3 a store into a code operand made only by a synthetic run | the join leaving the store out, the lift holding the byte constant and the store unrun | Y4, Y5, Y6 | deity-informant | exists (its test of that rule) |
| F4 a byte whose only store no certified run makes, tested by a frontier branch | synth not varying a byte without a certified store | Y4, Y5 | awhbitahl | missing |
| F5 three copies of a routine with a self-modified counter: one copy's store song-proven, one closed synthetically, one left open | the fold of copies with unequal sides, and the lowering rule of each store | Y5, Y6 | awhbitahl (the facts), deity-informant (the fold and lowering) | missing |
| F6 a routine whose composition closes a unit over states play never meets, with facts that differ there | G8's claim; exact against upper bound | Y2, Y3 | awhbitahl | missing |
| F7 a routine with a known count of units, situations and prefix passes | G7's counts, asserted exactly; a route tried out of order fails | Y7 | awhbitahl | missing |
| F8 one routine per refusal: no cover point, no cut, registers that differ, an input steering more than hardware writes | each refusal's reason and what was tried | Y8 | awhbitahl | to confirm against its tests |
| F9 a lifter stub that turns one constant into a variable | `tools/why.py`, `tools/stagediff.py`, `tools/triage.py` end to end | Y4, Y5, Y9 | gravity-inversion | missing, with G5, G6 and G9 |

## The loop

### Record

| What | Where | Why |
|---|---|---|
| A run's artifacts: snapshots, logs, the full finding records with their facts | `out/triage/<date>-<stamp digest>/` (gitignored) | They hold tune data and are regenerated from a stamp |
| Open findings, without fact values | `triage/open.json` (tracked) | The next run, another worktree or another agent starts from it; a PR that fixes a finding removes its entry, so the file changes with the fix and is never stale after a merge |
| Budgets | `budgets/*.json` (tracked) | The ratchet already lives there |

A finding:

    {"id": "emomyst:Y5:copy-variable",
     "symptom": "Y5", "target": "emomyst",
     "observable": {"command": "make readability AGAINST=origin/main",
                    "key": "emomyst:copy-variable", "value": 9, "budget": 5, "previous": 3},
     "construct": {"kind": "region byte", "addrs": [4617], "pcs": [6752]},
     "facts": ["<G2 records, in out/ only>"],
     "cause": "missing|wrong|extra|inexact|expensive|missing fixture|missing attribution tool|unattributed",
     "stage": "S4", "owner": "deity-informant",
     "fix": "a store only synthetic runs make is unrun",
     "evidence": "python3 tools/why.py emomyst --addr 0x1209 --expect constant",
     "gate": "make gate AGAINST=origin/main",
     "status": "open|handed: <repo>#<n>|fixed",
     "reduced": "out/triage/<run>/reduced/emomyst-Y5-copy-variable.sid",
     "manifest": "out/triage/<run>/reduced/emomyst-Y5-copy-variable.json",
     "test": "python3 tools/ask.py $1 variable:0x1209",
     "fixture": null,
     "first_seen": "<stamp digest>", "gaps": ["G2", "G6"]}

`reduced` and `manifest` are paths in `out/`; a run that lacks the file reduces again from `test`.
`fixture` names the committed test that pins the fix, once there is one. `gaps` lists the steps
done by hand. `cause: unattributed` is allowed only with `gaps` set.

### Reproduction

- Diagnosis and fixes iterate on a cut-down reproduction that runs in seconds: a fixture of
  [Fixture gaps](#fixture-gaps) where one shows the symptom, else the tune reduced by
  `tools/reduce.py` (planned; [reduce.md](reduce.md)). They never iterate on a curated tune's
  whole arc.
- The reducer takes the `.sid` that shows the symptom and an interestingness test: a shell
  command given a candidate `.sid` path that exits 0 while the symptom is present. It keeps a
  candidate only where the test passes and the cost (play calls to the whole state's repeat,
  image bytes play touches, or a number the test prints) did not rise, and writes the reduced
  `.sid` with a manifest of the test, the cost before and after and every accepted change. Both
  stay under `out/triage/<run>/reduced/`: a reduced tune holds tune data and is never committed.
- The test is the symptom's row of the table below, narrowed to the one construct, fact or
  count of the finding, so that the reduction cannot keep a different problem of the same
  class.

| Class | Interestingness test (`$1` the candidate) | Today |
|---|---|---|
| Y1 | `tools/ask.py $1 unbounded` (or `unmirrored`) | `python3 tools/liftcheck.py $1 OUT --frames N --json J; python3 -c 'import json,sys; sys.exit(not json.load(open("J"))["lift"]["unbounded"])'`: it builds and replays too. **GAP G10** |
| Y2 | `tools/ask.py $1 mismatch:N` | the same `liftcheck` JSON, `"sidtrace"` starting `MISMATCH`. For a mismatch at a late call the reducer's cost must be the call of first divergence, printed by the test |
| Y3 | `tools/ask.py $1 extent:ADDR=LO-HI` negated, `overrun:PC` | none: `tools/tabletruth.py` scores curated tunes against `tables.json`, which a reduced tune no longer matches. **GAP G10, G3** |
| Y4 | `tools/ask.py $1 variable:ADDR` | none by exit code: `info["fixed"]` in a REPL. **GAP G10** |
| Y5 | `tools/ask.py $1 'census:CLASS>=N@PC'`, `folded:PC` negated; for a regression `--stack` old against new | none narrower than a whole file's count; a budget is of the whole tune and means nothing on a reduced one. **GAP G10, G4** |
| Y6 | `tools/ask.py $1 'prg>=N'` under `--stack` old against new, or the construct's Y4 or Y5 test | none. **GAP G10** |
| Y7 | `tools/ask.py $1 'count:KEY>=N'`, `form:STATE=FORM` | only `timeout S python3 tools/transliterate.py $1 OUT --header t.h; test $? -eq 124`: wall time, which the host's load changes. **GAP G7, G10** |
| Y8 | `tools/ask.py $1 refused:REASON` | `python3 tools/proofsurvey.py one $1 \| grep -q '"outcome": "REASON"'` |
| Y9 | as Y5 or Y6 with `--stack` | none. **GAP G10** |
| Y10 | none: not a property of a tune | |
- The full gate over the five curated tunes, and any full certification, run once per change,
  before merge.
- A diagnosis that needs a whole-tune run to see its problem is itself a finding, of cause
  `missing fixture` or `missing attribution tool`, recorded with the fixture or tool it lacks;
  the fix of the original finding lands with that fixture.
- Cost is measured in counts (units closed, situations composed, passes over a prefix, calls
  played), not wall time, wherever a count exists (G7).
- Repeated expensive runs are a finding to remove at their source. Caching their results is
  not a remedy.

### Run

1. `git fetch origin`; in a new worktree of `origin/main`, `make gate AGAINST=origin/main`.
   Keep `out/gate-*.log` as the run's logs.
2. List symptoms: each `FAIL` step's log (Y1, Y2, Y3, Y5, Y6); `python3 tools/readability.py
   --report` and `virtuous-cycles -m prg report` for every key better than its budget (slack)
   and, against the previous run's values, every key worse (Y9); the slowest tests of
   `out/gate-test.log` and each lift's phase times (Y7); [Hygiene](#hygiene) (Y10).
3. For each symptom observed on a tune, write its interestingness test and reduce the tune
   ([Reproduction](#reproduction)). A symptom with no test that can be written is a finding
   of cause `missing attribution tool`.
4. On the reduced tune follow the symptom's [attribution path](#attribution-paths) and write a
   finding. Group findings that share a fact: one fact, one finding, every key it explains
   under `observable`. Fix iteration stays on the reduced tune.
5. Compare with `triage/open.json`: a finding there and still firing is persisted (keep its
   `first_seen`); one not there is new; one there and not firing is removed.
6. Rank: Y1, Y2, Y8 and any `inexact` cause first; then failing budgets (Y3 to Y6); then Y7;
   then Y9; then Y10. Within a rank, the finding explaining the most keys over the most tunes
   first, then the oldest `first_seen`.
7. Count `gaps` over the run's findings. The gap hit most is the next tool to build, ahead of
   any single finding it would have attributed.

### Fix and verify

- A finding is fixed in its owner's repository. A dependency's finding is filed there with the
  finding record and its `evidence` command; the dependency lands and releases first, then a
  gravity-inversion PR pins it (CLAUDE.md, *Merging lifter changes*). Its status is
  `handed: <repo>#<n>` until the pin.
- The fix is verified by the finding's `test` exiting nonzero on its reduced tune, then, once,
  by its `evidence` command on the full tune and `make gate AGAINST=origin/main` passing on
  every curated tune. It lands with a committed fixture ([Fixture gaps](#fixture-gaps), G11):
  the reduced tune is not one. A fix that moves the symptom
  to another key is a new finding, not a fixed one.
- In the PR that fixes or pins: remove the finding from `triage/open.json`, run
  `virtuous-cycles tighten` and commit `budgets/*.json`, so the improved value is the budget.
- A tool built for a gap lands with its test and replaces the **GAP** mark in this document
  with its command.

### Next run

The next run reads `triage/open.json` and the budgets. It first runs each open finding's `test`
on its reduced tune against the current stack, which takes seconds per finding: exit 0 is
persisted, nonzero is fixed and is confirmed on the full tune by the gate. It reports, apart: regressions (new
findings and Y9), findings that persisted with the number of runs since `first_seen`, findings
handed to a dependency whose fix is released and not pinned, and the budgets tightened since.

### Hygiene

Checked at step 2 of every run; each failure is a Y10 finding owned by gravity-inversion.

| Check | Command |
|---|---|
| main's CI is green | `gh run list --branch main --workflow ci --limit 1` |
| No budget has slack | `python3 tools/readability.py --report`, `virtuous-cycles -m prg report`: no key better than its budget |
| No accepted loosening is left on main | `budgets/readability.accepted.json` is `{}` |
| No code duplicates a dependency's | `pysayme` as `pyproject.toml` configures it. **GAP**: no `make` target or CI step runs it |
| Documents name what exists | every `tools/` path in `README.md` and `docs/` exists and every tool has a row. **GAP**: no check (deity-informant's `tools/doclinks.py` checks links only) |
| The pins are the dependencies' latest releases, or a finding says why not | `gh pr list --author 'app/dependabot'`: none open without a finding |

## Worked example

emomyst lifted with an awhbitahl release candidate in place of the pinned release.

| Step | Command or gap | Result |
|---|---|---|
| 1 symptom | `make gate AGAINST=origin/main` | `read FAIL`, `prg FAIL`: `emomyst:cognitive-complexity` 241 over 235, `emomyst:copy-variable` 9 over 5, `emomyst` PRG 11,042 over 9,251 |
| 2 sites | `wayward-eagle census --json ...`, `tools/fcomplex.py` | the functions and lines of the new sites |
| 3 what changed | **GAP G6**: the two stacks' facts were pickled and compared by hand | joined facts: `$1A60` (`STA $1209`) is in `executed`, its store's addresses are not in `accesses` |
| 4 construct | `tools/residue.py emomyst --cells`, `info["fixed"]`; **GAP G5** for one address | `$1209` is a region byte, was a constant |
| 5 fact | **GAP G2, G4** | the store is made only by a synthetic run; the join left it out; the lift lowered it from the instruction |
| 6 owner | [Owner of a fact](#owner-of-a-fact), rule 3 | S4, deity-informant: a store only synthetic runs make is unrun |
| 7 fix | deity-informant lands and releases, gravity-inversion pins | the finding's `evidence` no longer reports `$1209` |
| 8 verify | `make gate AGAINST=origin/main` | complexity 239 over 235, `dead-store` 2: a new finding |
| 9 second finding | **GAP G2**: sides read by hand | three closed sides start from states varying `$1191`, whose only store (`$11F1`, `DEC $1191`) no certified run makes: S2, awhbitahl |
| 10 close | `virtuous-cycles tighten`, commit `budgets/*.json`, remove the entries | budgets at the measured values, so the next drift of this size fails |

Between steps 1 and 2 the tune is reduced under the test `tools/ask.py $1 variable:0x1209`
(today a script reading `info["fixed"]`), and steps 2 to 9 run on the reduced tune; steps 1, 8
and 10 alone run on the whole one. Steps 1, 2, 4 (in part), 6, 7, 8 and 10 are mechanical today. With G1, G2, G4 and G6, step 3 is
`tools/stagediff.py A B emomyst` (`first: S2`, the `removed` access, `copy-variable` explained by
the construct at `$1209`), steps 4 and 5 are `tools/why.py emomyst --addr 0x1209 --expect
constant`, and step 9 is `tools/facts_where.py songset.pkl --addr 0x1191`, whose `changed[].stores`
has no `song` origin. The variant that diverged from the same cause (`vibrato_types`, `$D418` at
call 2) is the same finding under a second `observable`.
