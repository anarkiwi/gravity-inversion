# Triage tools

Three tools that answer, for one `.sid`, which fact caused a construct of the lifted C and
where that fact came from. They join what the dependencies record: deity-informant-evidence's facts and
their origins, deity-informant-memory's `because`, deity-informant's source maps and fold records. The
procedure they serve is [triage.md](triage.md); the tests they are used in and the reducer
are [reduce.md](reduce.md).

`jennings_handler.triage` builds the fact summaries and memory records directly
from the lift's analysis, compares their JSON for S1–S3, and indexes evidence
for address, object-end and instruction queries. The tools here connect that
evidence to the C constructs, folds and readability measures. Use the lift
snapshot directory with all three commands below.

A snapshot holds tune data: write it under `out/`, never commit it.

## Stage snapshot

    python3 -m sidlifter.stages SID --out DIR [--song N] [--no-synth] [--tables T]
                            [--scope length|forever] [--calls N[,N...]] [--hvsc ROOT]

One lift, as `sidlifter/transliterate.py` does it (`transliterate.transliterate` with its
`info_path` and `keep`), and every stage's product in `DIR`:

| File | Content |
|---|---|
| `stamp.json` | the PSID's SHA-256, the options, the scope held ([scope.md](scope.md)), each lifting package's version and source digest (`sidlifter/lifterstamp.py`) |
| `states.json` | each start state in the facts' order: index, label (the song), digest of its RAM |
| `facts.pkl`, `synth.pkl` | the certified `Facts` and the `Synthesized`, as `sidlifter/ask.py --snapshot` writes them and the evidence tools read them |
| `facts.json` | `song`, `synthetic` and `joined`: the element keys by kind (deity-informant-evidence docs/factsources.md) of the song set's facts, of the synthetic runs' and of `synth.join`; the `scope` held; each certificate record's `entry`, `form`, `kind`, `closed`, `calls`, `scope`, `claim`, `cost`, `exact` where the stack gives them; synth's `sides` (`[branch, target, outcome, why]`); `left_out`, the stores the join drops (`synth.unproven`, deity-informant-evidence 0.1.0); `dispatch`, the dispatch tables synth was given (deity-informant-memory's `Layout.dispatch`: `pc`, `operands`, `loads` as `[pc, base, start, end]`, `entries`, `targets`) |
| `layout.json`, `cells.json` | deity-informant-memory's `Layout.json()` as the lift took it, and `Cells.json()` of `cells.cells(layout)`: its decision from the facts alone, over the bytes the runs store |
| `because.json` | deity-informant-memory's `because` record of each byte of the image and each address a certified access takes |
| `info.json` | the lift's metadata with emitted C source maps, memory allocations and fold records |
| `lift.c`, `lift.h` | the single-text C the readability census reads, and song `N`'s header (default the start song's), of the [player](players.md) song `N` runs |

`--no-synth` lifts from the song set's facts alone; `--tables`, `--scope`, `--calls` and
`--hvsc` are `transliterate.py`'s, and the scope held is printed on a second line. A
pickle is read back only by the stack that wrote it; every other file is JSON or text, so a
snapshot written by one install is compared by another. It exits 2, with one line, where
the file is no PSID, certification refuses, or the header has no such song.

The portable emitter identifies memory arrays by their inclusive address ranges in
`info.json`. Use `name:memory_0` for the access groups of one allocation and
`line:16` for the instructions on one C line. The source map retains every originating
instruction on a line. An inlined operation uses its own address, excluding its caller.
Function records count the distinct mapped instructions, which can exclude eliminated
instructions. A goto with an ambiguous endpoint keeps its C line and target label.

`because.json` explains the certified memory analysis. `sidlifter/mirrors.py` lists the
overlap between stores and read views and identifies reads past the address space.
References below to construct records and `info.prov.json` describe archived snapshots.
Only these snapshots have the original printer's variable promotions and accessor rules.

## Why

    python3 -m sidlifter.why DIR QUERY [--json] [--expect song|synthetic|none]

| Query | Answers |
|---|---|
| `ADDR`, `addr:ADDR` | what the byte is (a constant, a variable, a region byte, a code cell), its construct records, deity-informant-memory's class, object and mirrors, each dispatch table holding it (the transfer, the load, the operand it feeds, its entry), and every access of it |
| `range:START:STOP[:STEP]` | accesses grouped by instruction and direction for START inclusive to STOP exclusive, with positive STEP (default 1). JSON includes the exact addresses, dispatch entries and individual fact origins. |
| `stride:ADDR` | all addresses of the layout field holding this byte, their spacing, promoted variables or exclusion reasons, signed word pairs and access origins |
| `end:ADDR` | why the object holding the byte ends where it does: the proof, the overrun entry, the highest access of each site behind the end |
| `pc:PC` | the constructs made from the instruction, its function, its executed fact and its facts in those constructs; synth's outcome of every side at the instruction (for a deopt its untaken edge among them); for a patched transfer its dispatch tables and their targets, the index range deity-informant-memory's layout bounds each table load to with its guards (and any entry outside it), the targets the lift gives it, and each operand byte play or synth stores (of the two after the instruction, up to one a fact executes) with what synth varies there and the stores that write it |
| `line:N` | the constructs named on line `N` of `lift.c` and the lifted function holding it |
| `load:LINE:COLUMN` | the specific indexed table read beginning at this one-based position and the load instructions contributing to it |
| `NAME`, `name:NAME` | a C variable, `trap(K)` or function |
| `fold:ENTRY` | each set of copies with that entry: folded or apart, the rule, and each element one copy has and a sibling lacks |

Numbers are decimal, `0x` or `$` hexadecimal. The output is what the thing is, one line per
link (construct, memory, mirror, end, entry, function, fold, side, dispatch, index,
transfer, operand, varied, fact), then
`origin KIND`: the strongest origin among the facts the chain ends in, `song` before
`synthetic` before `none`, then `scope ...`: the calls the snapshot's facts hold over. For an address those are its stores where it has any, else its
loads. `needs ...` lines name what the stack that runs `why.py` lacks.

For a deopt, a name, line or instruction query also shows stores at the deopt
site that the join excluded. An edge with no recorded origin can still lead
to a store that only synthetic runs made. The store link gives its address,
origin and reason for exclusion.

With readable pickles, deity-informant-evidence's `factsources.Sources` identifies the
song state with its route and claim, or the
synthetic run with its side, source state, call, the bytes it changed and who stores them,
and whether the join left the fact out. Without it the origin kind comes from `facts.json`
(an element of `song`, else of `synthetic` or `joined`, else `none`), the states of an access
from `facts.pkl` when available. If a lift with synthetic runs lacks a usable
`synth.pkl`, `why.py` uses the JSON for both sets and reports `needs synth.pkl`.

`--json` prints one record: `query`, `is`, `chain` (each link with its `link` kind, its
fields and its `text`), `origin`, `scope`, `needs`, and `expected` with `--expect`. Exit 0 where
answered, 1 where `--expect` names another origin kind than the chain ends in, 2 with one
line where the query names nothing or the directory is no snapshot. As a reducer test:

    python3 -m sidlifter.stages {} --out out/t && python3 -m sidlifter.why out/t 0x1209 --expect synthetic

### Strided state and signed updates

    make psid
    python3 -m sidlifter.stages fixtures/Emomyst.sid --out out/emomyst
    python3 -m sidlifter.why out/emomyst stride:0x1026
    python3 -m sidlifter.why out/emomyst stride:0x1050
    python3 -m sidlifter.why out/emomyst f1_write_sid_v_pw_hi
    python3 -m sidlifter.why out/emomyst 0x185E

The first query follows the pulse-width low byte through the three voices.
The addresses are `$1026`, `$102D` and `$1034`. Their seven-byte spacing
comes from the memory model. The lift records which C fields hold them
and which high byte participates in the signed sweep. The second query
shows the pitch field, including the load through the stored selector.

A function query reports normalized arguments, their original byte offsets,
and whether some uses still require a byte offset. An address query at
either anchor reports a shared indexed table view. These records come
from the printer. Older snapshots still show the field addresses, storage
and access facts where available. A missing variable alone gives no reason
for exclusion.

The S4 section of `stagediff.py --json` includes both versions of changed
`indices`, `signed_words` and `shared_views` records. Compare the earlier
stages first to distinguish changed evidence from a new use of that evidence.

### Worked questions

Why does Emomyst have a deopt at a function entry with no recorded incoming
edge from the reported source?

    make psid
    python3 -m sidlifter.stages fixtures/Emomyst.sid --out out/emomyst
    python3 -m sidlifter.why out/emomyst pc:0x19EB --expect synthetic
    python3 -m sidlifter.why out/emomyst pc:0x1B2D --expect synthetic

The synthetic paths reach stores at `$19EB` and `$1B2D`. The first writes
`$19F0`, the second writes `$2439` or `$243B`. The certified songs never
write those bytes. The join excludes the stores and the lift deoptimizes
at each site. The edge alone misses this evidence.

**Proposed S4 improvement**

In deity-informant 0.85.1, Emomyst's `f10` and `f11` each contain only a
call to `trap`. Four call sites still emit a second trap after the
call. The printer passes only `trap` in the nonreturning set to
c-clearly's `reduce_function`. Start with internal functions whose
only statement calls `trap`, and pass their names in that set too.
Use the function bodies as proof, independent of which songs ran.
Keep functions with a returning branch out of the set.

An isolated check with [c-clearly v0.7.4](https://github.com/anarkiwi/c-clearly/tree/v0.7.4) reduced the same C twice,
adding the `noreturn` attribute only to those two helper definitions
in the second input. The census counted 691 statements in the control
and 687 in the annotated output, with unchanged cognitive complexity.
This measures generated source. It does not establish a smaller PRG.

To test the change in the lifter, compare the same lift with and
without the extra names. Expect the four unreachable path checks at `$1ACC`, `$1AD5`,
`$1AE0` and `$1B40` to disappear from the C and its construct records.
Keep both entry traps and their store evidence. Check that S1 through
S3 agree with `stagediff.py`, then verify every song's SID replay and
the size and readability budgets.

**Other queries**

Why is `$1209` of emomyst a variable? In a snapshot taken before deity-informant-evidence 0.1.0, no fact takes it:

    $1209 is constant
    memory $1209: class byte, kind code, no object
    no certified or synthetic access takes $1209
    origin none
    scope forever (default)
    needs deity-informant-evidence 0.1.0

On a stack with deity-informant-evidence 0.1.0 it is a region byte, and the chain ends in one synthetic run:

    $1209 is a byte of region $1209-$1209, a code cell
    memory $1209: class byte, kind code, no object
    synth varies $1209: stores $1A60 synthetic unproven; changed by no run
    fact store $1A60 of $1209: synthetic run 48 of side $1A13->$1A60 from state 0 call 90, changed $19F2&FF=4B song data, stored by none; left out of the join: unproven store
    origin synthetic

Why did the copies at `$1051` of the fuzz player `fuzz-skip-0` not fold
(`fold:0x1051`)? One line per set (the first of five shown), then each differing
element once:

    copies $1051 $1061 $1071: apart, faults: copy $1051 runs $1051, by synthetic
    copy $1051 only: fact executed $1051: synthetic (run and changed bytes: needs deity-informant-evidence 0.1.0)
    copy $1061 only: fact executed $1061: song (route: needs deity-informant-evidence 0.1.0)
    origin song

What selects the targets of incoherent's patched `JSR` at `$0A65` (`pc:0x0A65`)? Each side
synth has there, the targets the lift gives it, and the operand byte play stores
(sides and facts abridged):

    side $0A65->$0828: closed, 0#18: $0C79&08=07
    side $0A65->$084B: unread, needs $1351, $1369
    dispatch $0A65: operands $0A66 from $0C4F-$0C5E at $09B8, targets $0809 $080F ... $085C
    patched transfer $0A65: lifted targets $0809 $080F $0816 $0820 ... $084B $085C
    operand $0A66 scalar (smc): stored by $09BB
    synth varies $0A66: stores $09BB song; changed by no run
    fact store $09BB of $0A66: song state 0 (certificate exact); 2 more synthetic runs

A byte a run changed names the kind the domain gave it, and a byte of a dispatch table says
which entry it is (`0x0C54`):

    dispatch table of $0C49: $0C54 is an entry (5) of $0C4F-$0C5E, loaded at $0C41 into operand $0C4A
    synth varies $0C54: stores - none; changed by run 3, run 4, ... run 13 as song data

## Stage diff

    python3 -m sidlifter.stagediff DIR_A DIR_B [--json]

Two snapshots of one tune (two stacks, two commits, with and without `--no-synth`). It
prints `first STAGE`, the first stage whose product differs, `scope A -> B` where the two
were held over different scopes, then per stage:

| Stage | Compared |
|---|---|
| S1 | certified fact elements added and removed by kind, grouped by pc (an address for a value kind): `deity_informant_evidence.facts.diff` of the two `facts.pkl` where the stack has it and reads both, else the same difference of `facts.json` |
| S2 | the joined facts the same way, and each side whose outcome changed |
| S3 | objects by start (end and proof kind), overrun sites, each byte's class and kind (`because.json`), mirrors |
| S4 | constructs added, removed or decided by another rule (a variable by its addresses, a check, deopt or goto by its instructions), bytes that became or stopped being constant, and the sets of copies whose fold state changed with their `why` (deity-informant's `cgen.folds.diff`) |
| S5 | where `lift.c` differs, each C function whose census moved (`c-clearly census`, as the readability ratchet runs it): complexity, lines, locals, statements and sites by class as `[a, b]`, with the S4 constructs on its lines and their pcs |

Functions are matched by the entry of the lifted function where deity-informant's provenance
names them, else by C name; a piece of a lifted function (`cgen_play_update`) reports its
owner's entry. `--json` prints `{"stamps", "first", "stages", "needs"}`. Exit 0 where nothing
differs, 1 where something does, 2 with one line where a directory is no snapshot or the
census cannot run. It reads JSON and text alone unless `facts.diff` is used, so either
install can run it.

## jennings-handler

The generic queries also run in jennings-handler, which works from its own run of the tune:

| Here | jennings-handler |
|---|---|
| `sidlifter/stages.py SID --out DIR` (S1 to S3) | `jennings-handler dis SID --run --synth --save DIR`: certified facts, synth's sides, deity-informant-memory's layout, cells and `because` records, the listing |
| `sidlifter/why.py DIR ADDR`, `end:ADDR`, `pc:PC` | `jennings-handler why DIR\|SID ADDR`, `end:ADDR`, `pc:PC`, and `side:B-T`, `sides`, `cell:ADDR[@PC]`, `repeat` |
| `sidlifter/stagediff.py A B` (S1 to S3) | `jennings-handler diff A B` (facts, sides, layout, listing) |

Use the handler's own snapshot directory for the commands in the right column.
The handler boots a C64 for init, including tunes that wait on the raster.
The lift uses its PSID power-on state. Those starting states can cause different
synthesis paths, as on Ghouls. For evidence about generated C, use the lift's
snapshot and its `line:`, NAME and `fold:` queries.

Readable snapshots use deity-informant's default rendering. C64 builds request
`compact=True` to preserve byte offsets, byte-wise carry operations and separate
table bases on the 8-bit target. Use the same rendering when comparing snapshots.

For example, `why.py DIR pc:0x148f` on Emomyst shows other song loads
with exactly the same observed bases and a constant displacement per site
and operand slot. The `base_group` link gives sorted bases and reads
as `[offset, pc, slot]`. Variable spacing rules out treating the observed
sequence as consecutive entries of one fixed stride. Matching sets alone
do not prove the reads use the same pointer at the same time.

## Discovery

`make discovery` lifts the curated and generated players and writes
`out/discovery.json`. `make readability` includes this step. Findings are
advisory. Compare two stacks over the same targets, keeping their names stable.

    python3 -m sidlifter.discovery old/*/lift.c --json out/base.json
    python3 -m sidlifter.discovery new/*/lift.c --against out/base.json --json out/new.json
    python3 -m sidlifter.discovery new/Emomyst --expect SHAPE_ID

Inputs can be stage directories or individual generated C files. The target
is the parent directory of a `lift.c` or the stem of another C file. The last
command exits 0 when the specified group survives and 1 when it disappears.
Use this predicate after lifting a reduction candidate. A compiler error
invalidates a run.

The tool follows immutable locals from branches, calls, returns, assignments
and array indices in clang's AST. Each sink has a numbered graph recording
operators, types, use of shared values and equality of constants. Names,
constant magnitudes and array bases are abstracted for grouping. Two sites
in one group can compute different values. Graphs with multiple operations
are included even when they belong to no known defect class.

- `compound-carry-candidate` identifies linked overflow comparisons. It also
  checks an immediately preceding assignment in the same block for a
  branch-local sum. The SSA pass must prove widths and polarity before rewriting.
- `stride` lists affine views by index declaration, scale and field offsets.
  `mixed` means the same name has another index scale or an unresolved access.
  Verify bounds, wrapping and aliases against layout and facts before changing storage.
- `packed-value` and `comparison-arithmetic` classify graphs by the operations
  they contain. Correct word reads and ordinary comparisons can appear here.

Within each family, `frontier` marks groups for which no other group covers
at least as many targets and operations with one strictly better. Operations
are summed over sites, including overlapping slices. For stride groups the
measure counts accesses. The report shows these groups first, then other
groups, each ordered by operation count. Use `--limit` to adjust console
examples. JSON retains every site, including input lines and temporary names
for expression graphs. With stage snapshots, `pcs` lists candidate instructions
from constructs on these lines, restricted to the owning function where known.
Use `why.py DIR line:N` for each contributing line and `stagediff.py OLD NEW`
for stage attribution. An empty list means no recorded match.

`--against` with `--json out/new.json` writes `out/new.delta.json` by target
and shape. A change can move a computation between groups. Inspect both sides
and check the compiled replay, cycle counts, code metrics and readability
before deciding whether the change improves the lift.

## Typed word triage

Discovery writes `NAME.triage.json` next to each `NAME.json` report. Each
partition gives the metric, reason, count, distinct lifts, group ids, an
example, the implementation to inspect and a command listing all sites.
The partitions add up to the raw count for that metric. Run the following
from the checkout that generated the report.

    python3 -m sidlifter.lifttriage out/discovery.json --metric split-word
    python3 -m sidlifter.lifttriage out/discovery.json --reason frequency/ambiguous-low-half
    python3 -m sidlifter.lifttriage out/discovery.json --metric sid-word --target emomyst
    python3 -m sidlifter.hvsc_discovery --out out/base --rescan

`--rescan` reuses successful HVSC C and header files. Rescan both versions
before comparing if the metrics have changed. For full fact chains, use
stage snapshots as discovery inputs. The reason query prints `why.py`
commands for the contributing lines and addresses. Ordinary readability
lifts keep the layout and provenance alongside the C as `.info.json` and
`.prov.json`. Refer to the complete snapshot for evidence beyond them.

| Metric | Unit | Interpretation |
|---|---|---|
| `sid-word` | One resolved byte write of a logical SID word | Classifies scalar producers including branch alternatives. A comparison feeding a high-byte sum merits checking for lost carry. Constants and byte extractions also appear for context. |
| `split-word` | One explicit assembly of two byte subscripts | Follows immutable copies. Shared field reader definitions are excluded when their provenance is present. |
| `sid-byte-pair` | One inferred pair of reads | Follows direct calls, copies, returns and state stores from typed sinks. Also recognizes interleaved pitched records. Explicit assemblies take precedence. |

The register model uses pysidtracker's offsets and vagrant-moses' voice and
mirror mapping. Frequency is 16 bits split at bit 8, pulse width is 12 bits
split at bit 8, filter cutoff is 11 bits split at bit 3. Classification
preserves the independent physical writes. Value flow excludes index and
branch-condition operands. It includes possible producers across assignments,
so it cannot by itself prove that operations may be combined. An unresolved
address has no assigned hardware type.

For a common affine index, the analyzer reads the emitted initializer through
the expanded macro base and observed field stride. It checks an ascending
sequence of unsigned words for octave doubling over every pitch class.
For integer values rounded independently, the octave differs from twice
the lower frequency by at most one unit. `pitch` records the matched span,
stride, lanes, octave checks and pysidtracker's high-byte ramp result.
For runs with Jennings facts the report checks the matching lanes at
the actual stride, including the pitch sequence's start and the alignment
between arrays. For other typed pairs it uses each declared field extent.
`ranges` records readers, writers, distinct bytes read, whether the first byte
was read and the strongest read origin. The range command includes both
reads and writes. Use the per-address evidence to distinguish synthetic
from song reads. Range membership alone cannot identify which consumer
accessed a byte.

This is evidence of a frequency view. It does not certify the whole table,
its bounds, or the absence of other byte consumers. Short, modified or
non-octave tunings can lack this evidence.

For parallel tables the report compares the observed low/high order with
the layout's field tags and declared word pairs. `ambiguous-low-half`
means the possible low half also carries the high tag for every shared
sink. `layout-word-emitted-as-bytes` means the layout already paired the
fields. Check C generation in that case. Unequal extents remain visible
in the type record. `missing-origins` and `missing-layout` identify gaps in
the available evidence. The implementation named by `inspect` is a place
to investigate. A generic graph shape alone cannot establish a failed rule.

### Striped words

A pair of byte arrays can implement one logical table. The
[6502 layout example](https://github.com/ilmenit/CC65-Advanced-Optimizations#05---replace-array-of-structs-to-struct-of-arrays---305-ticks-10-speedup-often-more-with-bigger-code)
uses separate fields to avoid scaling an index. [Oscar64](https://github.com/drmortalwombat/oscar64/blob/main/oscar64.md)
offers `__striped` for this layout. A portable read view for LLVM-MOS can
use existing byte arrays at independent addresses.

```c
static inline uint16_t note_frequency(uint8_t i) {
  return freq_lo[i] | ((uint16_t)freq_hi[i] << 8);
}
```

Count the reconstruction at a consumer as evidence to investigate. A
declared field reader encapsulates the layout and is excluded from
`split-word`. Keep byte access when only one lane is in bounds or the
lanes change between reads. Verify SID write order, linked code size
and replay cycles independently. Inlining alone cannot guarantee that a
word operation avoids register spills.

### Packed SID fields

`sid-field` counts each named field at a resolved packed register write.
Attack, decay, sustain, release, waveform, gate, sync, ring modulation,
test, resonance, routing, filter mode, volume and voice 3 mute have
independent producers. A single register write may contribute several
fields. These counts describe coverage and expression structure.

    python3 -m sidlifter.lifttriage out/discovery.json --metric sid-field
    python3 -m sidlifter.lifttriage out/discovery.json --reason sustain/arithmetic

The analyzer follows immutable locals and tracks the low eight bits through
constant shifts and bitwise masks. It reports a field constant, a scalar,
a table read, arithmetic, mixed contributors or an opaque expression.
Arithmetic stops the trace because carries can cross field boundaries.
A scalar may hold saved state. Its identity alone cannot prove the stored
bits match a previous SID write. Each reason query prints the contributing
expressions or decoded constant and the bit range.

Writes directly in `cgen_init` have the `init/` reason prefix. For a
distinct write count across fields, use the tuple of target, function and
`write` (one-based ordinal of the `io_write` call in AST order). This
distinguishes macro expansions sharing one line. Counts are static sites,
independent of execution frequency.

For paired reads, `load_pcs` identifies the instructions of the low and
high subscripts separately using the emitter's table identifier, line
and column. An empty lane has no exact attribution. The broader `pcs`
list can include unrelated constructs on the same lines. The matcher
uses `pysidtracker.notefreq.frequency_span` for strided octave evidence
and `deity_informant.memory_adapter.extents.word_reason` to explain the layout decision.

### Certified memory reads

The snapshot, readability fixtures and HVSC discovery runs save
`<stem>.memory.json` from Jennings Handler's `memory.evidence` on the certified
song layout used to bound synthesis. The report includes accesses, register
aliases, value-flow sinks, split arrays, pointer targets, scratch bytes and
written instructions. An interrupt lift without a play layout has no report.
Older snapshots remain usable without one.

Discovery ranks `semantic-read` findings by evidence. `load/` matches the
emitter's line, column and array to certified load PCs. `address/` matches a
constant region read to possible readers at that address. The latter does
not attribute the C expression to a particular instruction. Bank-specific
accesses stay in the report and are excluded from flat matches.

The reason names the most specific evidence available for a reader, in order
of shared voice index, split table, record stride and value flow. Readers with
the same reason at one C access count once. A C access may have multiple
reasons. A shared index requires the same reaching definitions and index set.
It does not establish a temporal pairing or a safe rewrite.

    python3 -m sidlifter.lifttriage DIR/discovery.json --metric semantic-read --reason load/shared-voice-index
    python3 -m sidlifter.why DIR load:LINE:COLUMN --json
    python3 -m sidlifter.why DIR addr:ADDRESS --json
