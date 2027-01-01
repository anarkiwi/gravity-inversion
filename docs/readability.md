# Readability ratchet

[c-clearly's census](https://github.com/anarkiwi/c-clearly/blob/main/docs/census.md)
lists each readability defect of C by class: clang-tidy's checks and checks over clang's
AST, keyed to a decompiler-fidelity taxonomy. [virtuous-cycles](https://github.com/anarkiwi/virtuous-cycles)
holds its counts, per generated file and class, and each file's total cognitive complexity,
to `budgets/readability.json`, which may only tighten. Each translation is read as one file
(`transliterate(psid, header)`, its single-text form): how it is split into translation units
changes no count.

    make readability          # generate, then virtuous-cycles check of both views and word arithmetic below
    make readability AGAINST=origin/main   # also fail if a budget loosened
    virtuous-cycles tighten   # after an improvement; commit budgets/*.json

`sidlifter/readability.py [TARGET...]` writes the translation of each tune and fuzz player
(`fuzz-<style>-<seed>`, the residue census' targets) to `out/readability/<name>.c` and
`.h`, and two [views](#accessors) of it to `typed/` and `bytes/` there; `virtuous-cycles.toml`
runs the `c-clearly-census` adapter over each view. Keys are
`<name>:<class>`, every class of every file held (zero where it has no site), and
`<name>:cognitive-complexity`, `<name>:locals`, `<name>:locals:<reason>` (definitions of
local variables by why they exist: `single-use`, the removable temporaries, `multi-use`,
`clobbered`, `check-only`, `merged`, `unused`; c-clearly's
[locals by reason](https://github.com/anarkiwi/c-clearly/blob/main/docs/census.md#locals-by-reason)),
and `<name>:statements` (the file's largest function), as held below; `<name>:lines` is not
held (`lines = ""`), since it follows clang-format's wrapping.
`opaque-name` and `raw-memory` are held as one key, `<name>:opacity`: their sites weighted
by the adapter's `combine` option in `virtuous-cycles.toml` (`opacity = opaque-name +
2 × raw-memory`, since a raw-memory subscript carries an opaque array name and a number).
`statements` is held as `<name>:size` (the statements of the file's largest function), and
locals by their total alone (`reasons = ""`): a rewrite trading one kind of local for
another moves no key, while `virtuous-cycles report` without the option still lists each.
`sidlifter/liftcheck.py` reads the same weights and shows opacity beside its components.

The magnitude keys `*:size`, `*:locals` and `*:opacity` have a tolerance of 0.05
(`[metric.tolerance]`): `check` fails only on a value over its budget × 1.05, while `tighten`
still lowers a budget to any strictly better value and never raises one. Every other key,
counts of defect classes and `cognitive-complexity`, is exact.

## Accessors

The lifter's header defines a fixed vocabulary of accessors, listed in
`deity_informant.cgen.lookaside.MACROS`: `word(w, i)` and `word_set(w, i, x)` read and write
entry `i` of a word kept as arrays `<w>_lo` and `<w>_hi`, `word_at(a, i)` reads the word at
elements `i` and `i + 1` of `a`, and `data_at(o, a)` is the byte of `o` at the program's address
`a`. A reader learns them once. The census counts C after macro expansion, so it would charge
each use the accessor's body again: `word_set` a loop, a local and four statements.

`sidlifter/accessors.py` gives two views of a lift, each held by its own metric:

| metric | counts | a word written is |
| --- | --- | --- |
| `readability` | `out/readability/typed/`: each accessor one typed access of its operands | one statement |
| `bytewise` | `out/readability/bytes/`: each accessor spelled out (`cgen.reader.Lift.bytewise`) | two statements |

Neither stands for the other: a change that moves only `readability` is a change of accounting
or of spelling, one that also moves `bytewise` is a change of the code. The rules are the same
for every lift and for hand-written C:

- An accessor is recognised by its definition, which has to be the lifter's own text. A macro
  of another name or body, or one defined twice, is counted expanded.
- Operands are counted in full: a condition, call or opaque name in one costs what it does
  outside.
- C without accessors is the same in both views, and no class is weighted or left out.

`sidlifter/fcomplex.py`, `sidlifter/liftcheck.py`, `sidlifter/attribute.py` and `sidlifter/stagediff.py` count
the typed view. Tools that look for patterns in the source read the bytes.

## Word arithmetic

The census counts statements, locals and nesting, so a word put together from bytes inside an
expression costs it nothing. The `wordmath` metric (`sidlifter/wordmath.py`, through the `command`
adapter) counts what 16-bit arithmetic the C still does in bytes, from its syntax tree, and holds
it to `budgets/wordmath.json`:

| key | a site is |
| --- | --- |
| `<name>:carry` | a truth value added or subtracted: a comparison, or a local that only ever holds one |
| `<name>:join` | two bytes made a word, one shifted left by 8 |
| `<name>:split` | a word's high byte, shifted right by 8 |

A shift by another count is not a byte's, and a carry tested by an `if` is not counted. An
[accessor](#accessors) reads or writes a word as one, so it is no site; its body is the header's.

## PRG bytes

The `prg` metric holds the bytes of each generated tune's `build/gen.prg` (tunes setting
`GEN := 1`) to `budgets/prg.json`, through the `command` adapter running
`sidlifter/prgsize.py` (`{tune: bytes}` as JSON; a tune not built is an error). Bytes are
compiler output and are information only: the merge gate holds the code metrics instead.

    make prg                  # build, then virtuous-cycles -m prg check
    make prg AGAINST=origin/main

Whether a PRG fits the C64 memory map is the link's ([diagnostics.md](diagnostics.md)).
The code's information, redundancy and lift bytes per instruction, each within its measured
compiler noise, are the `codemetrics` metric ([codemetrics.md](codemetrics.md)).

## CI

CI runs `make readability AGAINST=origin/main` and `make codemetrics AGAINST=origin/main`
(`virtuous-cycles check --against origin/main` of each metric): no value may exceed its
budget beyond its tolerance, and no budget may loosen unless the loosening is accepted. An
approved loosening is listed in the metric's `budgets/<metric>.accepted.json` (`{key: {"from", "to",
"reason"}}`, `from` and `to` exactly main's and the PR's budgets) in the PR that makes it. After
merge the entry is stale against the new main and fails the check, so a follow-up PR empties the
file to `{}`. Budget files merge by keeping the stricter value per key:

    git config merge.virtuous-cycles.driver 'virtuous-cycles merge-driver %O %A %B %P'
    git config merge.virtuous-cycles.name 'keep the stricter budget per key'

(`.gitattributes` assigns `budgets/*.json` to it, except the accepted file, which merges as text.)

## Measuring a reducer change

The c-clearly harness measures a c-clearly checkout (`WE=DIR`, required) against a
sidlifter checkout in its deps image: `sidlifter/gi_measure.sh GI_DIR OUT [TUNE...]` builds,
checks and ratchets each tune; `sidlifter/gi_keys.py GI_DIR BASE NEW...` compares runs by the ratchet
keys and `sidlifter/gi_table.py GI_DIR LABEL=OUT...` tabulates them. `sidlifter/gi_lift.sh`,
`sidlifter/gi_lift_path.sh` and `sidlifter/gi_regen.sh` write the readability C with it,
`sidlifter/gi_check.sh` runs the per-tune SID-write checks, `sidlifter/gi_combos.sh` lifts once per
combination of its optional rewrites and `sidlifter/gi_census.sh` takes the census of an output.
`sidlifter/sid_gate.sh` checks a tune built from given C, `sidlifter/reduce_bench.sh` times the reducer
on captured calls (c-clearly's `tools/reduce_bench.py`), and `sidlifter/translate.py` reruns one
`cgen.translate` from a saved-inputs pickle.

## Reading generated players

A normal tune build writes `gen/reading/<tune>_play.c` alongside the original
units. The readability command writes `out/readability/reading/<name>.c`.
Keep the reading copy with its matching header. Reading copies are excluded from
the compiler unit list and the baseline census. CI sets `READING_ARGS=--no-reading`
to omit these copies while retaining every input to discovery and the census.

The reading copy factors guards and independent regions when no census class,
total cognitive complexity, local count or maximum function statement count
increases. If a cost rises, the copy retains the original control flow.
SID comments suggest roles from backwards data flow and repeated updates.
A role can describe a shared input or an indexed lookup. It is an inference,
not a declaration of the variable's type or lifetime.

The reading copy also uses private macro aliases for anonymous storage.
For example, if either branch assigns a byte that reaches the SID control
register, both sources can acquire control names. Each local write ends the
previous definition on that path. The analysis follows loop back-edges,
switch fallthrough, jumps, arguments and return values. It skips ambiguous
local bindings and keeps the original spelling for conflicting register uses.
Arithmetic updates can identify counters, increments, masks and accumulators.
The aliases expand to the original symbols and require no header changes.

### Cursor and layout recovery

For generated players with a matching header, `reading.emit` runs
`recovery.pipeline.recover` before the region and SID annotation passes.
The reading directory contains a private copy of the header with aliases
and field accessors. The compiler continues using the source and header
in the parent directory. Single files without a generated header still
receive storage names where the evidence permits.

1. Track saved cursor positions, strides, redirects and helper returns.
   Recover shared decoder bodies and command prefixes.
2. Infer table extents, record columns and split addresses from declarations,
   index expressions and the flow of stored values. Give typed byte pointers
   to fixed and indexed locations in backing storage.
3. Resolve indirect accesses and name fields, timers, mode selectors and
   global byte roles. Propagate roles across branches using the definitions
   reaching each read.

An indexed byte is read through a typed pointer, `column_r0_2c[voice]`, or,
when that form is refused, as a member of the record its index selects:

```c
struct __attribute__((may_alias)) r0_row { uint8_t r0_row_pad_00[44]; uint8_t column_r0_2c; };
#define r0_row(idx) ((struct r0_row *)(R0 + (idx)))
#define column_r0_2c(idx) (r0_row(idx)->column_r0_2c)
```

The record starts at the array plus the index and its members lie at the
constant displacements, the address arithmetic of the subscript it replaces.
The index is any one byte operand: a byte variable, a conversion to
`uint8_t`, or an element of byte storage. A byte operand or-ed with a
constant whose low byte is zero, `(uint8_t)(sp - 1) | 0x100`, is that operand
plus the constant. A sum converted to `uint8_t` before
it indexes, `R0[(uint16_t)((uint8_t)(0x2E + x) - 2)]`, is read as `0x2E + x`
only when no value of `x` reaching the subscript wraps it. `recovery.valuesets`
proves that for a byte variable nothing stores into: the values of a `static`
function's parameter are those its callers pass, those of a local the values
of its initializer, each narrowed by the conditions of the branches enclosing
the use and by earlier branches that always leave, unless a label or an outer
`case` lets control into the region. Sets grow to a fixed point over the call
graph.

`record_views` runs after `local_names`. A byte read through a 16-bit address, by the
`*_record` and `*_indirect` accessors, `CGEN_IX`, `cell_at` or a subscript
`block[address + k - block_ORG]`, becomes a member of the record
at that address: `c0_at(address)->field3` for a constant displacement,
`c0_at(address)->bytes[offset]` otherwise. The accessor macros of the header
are defined over the same records, so a call that stays reads them too. The
stage is dropped when it leaves more raw-memory subscripts than it found.

The default reading copy uses both fixed and indexed views without invoking
a C64 compiler. The [cohort benchmark](cursor-study.md#automatic-recovery)
also offers object comparisons and records its choice of views. Neither path
uses a player family identifier to infer layouts.

## Local names in reading copies

The final branch pass follows byte copies through arguments and returns.
It names unmodified, unescaped `uint8_t` locals and parameters spelled
`vN` when the evidence selects a single role. For example, a helper
parameter passed to SID frequency low becomes `frequency_lo_value`.
A byte sent to both frequency low and frequency high keeps its original name.

In the report returned by `recovery.pipeline.recover`, inspect
`branch_roles.local_evidence[function][identifier]` for the selected role
and the producer and consumer sites (`origins` and `uses`). Lines refer to
the C entering the branch pass. A null role records conflicting evidence.
The `locals` map gives the final spelling within each function.

### Mutable locals and musical arithmetic

For a mutable byte, the branch pass collects evidence per reaching definition.
A rename requires one common role across all definitions, including the
incoming value of a parameter. A bare declaration can be skipped only if no
read can see its initial value. Escapes, embedded writes and unreachable
definitions block the rename. Inspect the `definitions` list in
`branch_roles.local_evidence` for each site's line, column, producers,
consumers and inferred role.

The `music` pass recognizes paired low and high frequency or pulse
columns on a stable lane. It follows additions and subtractions with paired
adjustments, and recognizes inline arithmetic written back to the same low
byte. For example, a split frequency update can read as

```c
sid_frequency_word_t frequency_word =
    (stored_frequency_lo[i] | ((uint16_t)stored_frequency_hi[i] << 8)) -
    (step + borrow);
stored_frequency_lo[i] = frequency_word;
```

The private header expands each type alias to the declaration's original
integer type. The pass preserves casts, byte truncation and operand order.
A frequency table index describes a subscript. Its scale and tuning remain
unknown. The `music` report records aliases in `types`, renames in `locals`
and candidate roles by function and source line in `evidence`.

For split arithmetic the low-byte comparison must supply the carry or
borrow consumed by the high-byte operation. At least one low/high input
pair must come from the same known word and lane. A private macro such
as `sid_frequency_delta(lo, hi)` exposes the adjustment while preserving
the original unsigned shift and leaving any carry input visible.

### Cell machines

The `cells` pass classifies each persistent cell that play reaches by its
stores and its consumers, and aliases the generated spelling to a role.
The evidence is structural:

| evidence | role | name |
| --- | --- | --- |
| stores step by a negative or positive constant | countdown, counter | `<what it gates>_countdown`, `<table>_pos` |
| stores add a non-constant value to the cell | accumulator | `<register>_accumulator` |
| stores are constants or restores only | mode | `<what its guards decide>_mode`, `_flag` |
| the value reaches one SID register | latch | `stored_<register>` |
| the value is copied whole into one named cell | latch, constant | `stored_<cell>`, `<cell>_reload`, `<cell>_preset` |
| the value is added into one named cell | parameter | `<cell>_step`, `<cell>_offset` |
| the value is compared with one named cell | parameter | `<cell>_limit` |
| the byte forms half of an address into one stream | cursor half | `<stream>_base_lo`, `<stream>_base_hi` |
| a read-only table read through one cursor at one offset | operand | `<cursor>_<consumer>`, `<cursor>_operand<address>` |
| a constant used as an `io_write` address | register | `SID_V2_CONTROL` |

A value is followed through immutable copies, reassigned locals, helper
parameters and helper results. A voice register offset counts only when it
is a constant, a parameter whose every call passes one, or a table of voice
strides that play never stores into. Conflicting evidence keeps the
generated name, as does a block subscripted at more than one displacement.
A constant takes `<value>_limit` or `<value>_match` from the one named
value it is ordered or tested for equality against, and `<index>_table_org`
when it is the address one named index is added to. A cell declared in the
source and passed to an accessor macro keeps its generated name, because an
alias would expand inside the macro argument. Names resolve in rounds, so a cell named in one round is evidence in the
next.

The literals a mode is compared with or set to become macros named by the
transition their arm performs, e.g. `PLAY_MODE_WRITE_CONTROL`. A local that
only holds comparison results and enters sums with one sign is `carry` or
`borrow`. Enumerators and extent macros of a renamed cell follow its name.

The pass runs again after `local_names` and `record_views`
(`cells_after_locals` in the stats), so a constant compared only with a
local or a record member can take its name. It repeats there until a round changes nothing, since a name one
round gives is evidence for the next.

`cells.machines` records each named cell's generated spelling, role,
transition counts, values, state names and source lines.
[stategraph](flowgraph.md#guarded-updates) writes the same summary for
every cell of a reading pair.

### Helper names and SID addresses

The `routines` pass names generated static helpers by direct state stores
and SID writes. For example, `subtract_frequency` requires a typed word
subtraction followed by a matching low-byte writeback. Private aliases
expand to the original function names. Other helpers and labels take the
one transition their stores perform on one cell machine: `advance_` and
`tick_` for constant steps, `modulate_` for accumulation, `load_` for
copies and `reset_` for constants. A helper without effects whose result
has one consumer is `compute_<consumer>`. Inspect `routines.evidence` for
the action and its source lines.

The `registers` pass names literal SID addresses. In
`SID_V1_CONTROL + offset`, the name describes the literal base only.
Gate and volume masks require a fixed register destination. The
`registers.sites` map records each alias and its source lines.

Use [stategraph](flowgraph.md#guarded-updates) on the reading pair to follow
the resulting names through branches and helper calls.
