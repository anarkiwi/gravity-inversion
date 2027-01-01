# Reading copies over a lift archive

`sidlifter/recovery/benchmark.py` recovers every lift of one or more cohort directories and
decides, per lift, whether its reading copy may replace the lift it was made from. Run it in
the image that has gcc, mos-c64-clang, clang-format, c-clearly and the pinned jennings
stack (the Docker discovery stage):

    export PYTHONPATH=.
    python -m sidlifter.recovery.benchmark COHORT [COHORT...] OUT -j 24 [--baseline EARLIER]
    python -m sidlifter.recovery.benchmark COHORT [COHORT...] OUT --partial      # summarize what is stored
    python -m sidlifter.recovery.benchmark COHORT OUT --no-mos --keys KEYS.json  # census and host object only

A cohort holds `<case>/lift.c`, `lift.h` and optionally `status.json` (`interrupt`,
`scope.calls`), with an optional `sample.json` whose `selected` names the cases and their
families. A case found in several cohorts is taken from the first that holds its pair.
`--keys` restricts the run to a JSON list of cases.

An interrupt-path lift has no `tune_init` or `tune_play` to link. With `--hvsc C64Music` it is
compiled for the host and run against its SID, `path` in `sample.json`, on jennings-handler's
timed machine for the cycles `info.json` records. Without the option it is `unrunnable`.

Each lift runs in its own interpreter with a time limit, so an exception, a fault or a
timeout is recorded for that lift (type and innermost recovery frame) and the run goes on.
`OUT/<case>/result.json` is reused by a later run made with the same recovery sources and
options; `original.json`, the input's own measurements, only depends on the harness and is
also read from `--baseline`.

## Validation

1. The input is compiled by host gcc, its census is taken, and it is linked with
   `sidlifter/c64/driver.c` by `mos-c64-clang -Os` and run under jennings (`sidtrace.trace_prg`) for
   init and `scope.calls[0]` play calls (3000 where the lift states none). The run records
   every I/O-page write per call in order, the PRG bytes, the 6502 cycles and the most
   cycles of one play call. A lift that does not compile, link or finish its calls is
   `unrunnable`, with its cause: the first compiler or linker diagnostic with names and
   numbers removed, `run: trap (<kind>)` with the kind `info.json` lists for the trap
   number, or `run: cycles` when a call exceeds the per-call cycle limit.
2. The pipeline's result is `identical` when its mos object equals the input's. The run of
   the input then stands for it.
3. Otherwise the result is built and run as the input was, and is kept (`replayed`) only
   if every call's writes are equal and its PRG bytes, total cycles and peak cycles are no
   higher. If it is refused, `recovery.pipeline.recover` applies its stages again one at a
   time and keeps each stage only if the pair it produces passes the same test, so one
   stage that costs bytes or cycles does not discard the others. `rejected` lists those
   stages and `reasons` why.

Typed views are chosen by the same test, per raw block. Each mode in turn is offered for
all blocks still untyped, then for one block at a time, on top of the views already kept;
`views.blocks` maps each block to the mode kept for it. Pointer views come first, and a
refused pointer or record view that read a byte sum through its conversion is offered once
more with the conversion kept as the index. The record views that follow keep the
subscript's own address arithmetic, so their object normally equals the input's.

Both arms are compiled to `lift.o` and `driver.o` inside their own directory and linked
with one linker thread. The llvm-mos LTO code generator still orders some decisions by
address, so two links of the same objects can differ in size and cycles. The link runs
under `setarch -R` where the host allows it, which makes it repeatable; a container with
the default seccomp profile does not, and a refusal by a few bytes or cycles there can be
that variation rather than the candidate.

Census totals count a reading copy only for `identical` and `replayed` lifts; every other
lift counts as its input. `summary.json` holds the tiers, the causes with an example case
each, the stages refused, PRG bytes and cycles of both arms over the validated lifts, the
totals of every census class and cost for the input (`before`), the `--baseline` run's
accepted copies (`baseline`) and this run (`after`), each for all lifts, play lifts,
interrupt lifts and validated lifts, with the cases where a value rose over either
reference. `attribution` lists what stays unnamed: opaque identifiers by declaration kind
and name shape (digits and address tags replaced by `N`), and raw-memory subscripts by
array, with sites, bindings, lifts and families.

The comparison is between a lift and its reading copy. It does not compare either with
the original SID file; `sidlifter/liftcheck.py` does that for one tune.

## Local names

`recovery.local_names` names the scalar locals and parameters the census
still counts as opaque. Bindings that hold one value are solved together: a parameter and
the bare arguments passed to it, and the two sides of a plain copy. A name is taken, in
this order, from

- the role every read agrees on: a subscript of named tables (`<table>_index`, the words
  the tables share, or `index`), an offset added to an I/O address (`register_offset`), the
  one SID register it is written to (`<register>_value`), the one named cell it is stored
  to (`new_<cell>`), or the parameter it is passed as. Tests, returns, stores to unnamed
  storage and updates of the binding itself assign no role.
- the one name all of its definitions produce: a read of named storage
  (`<storage>_value`), a call (`<function>_result`), or one operation on named operands
  (`_low4`, `_bit7`, `_times2`, `_div8`, `_plus_<b>`, `_word`, `_hi`, `_carry`, ...). A name
  describes at most two operations.
- the one way it is combined with named storage (`<storage>_mask`, `_offset`,
  `_subtrahend`, `_set_bits`, `_toggle_bits`).
- its writes, when each only steps it one way (`up_counter`, `down_counter`).

A name declared in several blocks of one function is solved as one binding per block.
Bindings of one such name given the same role share its spelling, and a block whose
binding has no evidence keeps the generated name. A member read `s->field` names its
value by the member, a call through a named parameter by `<parameter>_result`, a literal
shift followed by a mask by the bits kept (`p_bit0`), and a literal minus a named value
by `<value>_from_<literal>`.

Conflicting or missing evidence leaves the original spelling. Prototypes take the
parameter names of their definitions. `stats["local_names"]["evidence"]` records each
name's source and declaration line.

## Cohort measurements

Sums over the lifts the judge validated, at the commit that adds this section. "Main" is
the reading copy of the pipeline before record views, value sets and block-scoped local
names, accepted or refused by the same judge; opacity is opaque names plus twice the
raw-memory subscripts.

| cohort | lifts validated | opacity main → now | opaque names | raw-memory |
| --- | --- | --- | --- | --- |
| five curated | 5 of 5 | 319 → 81 | 263 → 73 | 28 → 4 |
| dev sample | 178 of 300 | 8836 → 1891 | 5476 → 1637 | 1680 → 127 |
| test sample | 167 of 300 | 8866 → 2042 | 5006 → 1562 | 1930 → 240 |

Complexity, locals, statements and every other census class are equal or lower in each
validated lift; lines grow by about 4%. PRG bytes, cycles and peak cycles of the validated
lifts sum lower than the inputs' in both samples. The lifts not validated are those whose
input does not link or run under the harness, most of them interrupt-path lifts.
