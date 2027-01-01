# Value-flow graphs and state machines

How the song bytes and state of a generated `.c` become SID writes, as a graph per player
family, and the state machines under it. Tools: `sidlifter/irflow.py` (value flow of the LLVM
IR), `sidlifter/flowgraph.py` (graph), `sidlifter/flowsegment.py` (state machines),
`sidlifter/condition.py` (lift, hand conditioning, trace check and graphs per family).

    python -m sidlifter.condition [family ...]        # build/flow/<family>/{gen_*.c,graph.*,machines.*,row.json}
    python -m sidlifter.flowgraph PSID OUT            # whole-program graph of a lift
    python -m sidlifter.flowsegment OUT GEN.c         # play's state machines of a (conditioned) .c
    python -m sidlifter.flowsegment OUT GEN_*.c --header GEN.h  # of translation units

Set `CLANG=clang-22` and `LLVM_LINK=llvm-link-22` for `llvm-irbridge` to
match the LLVM 22 version in `llvmlite`. Docker sets both variables.
Trace checks use `CC=mos-c64-clang`, graphs use `dot`, and `HVSC` defaults to
`/scratch/datasets/hvsc/C64Music`.

## Comparing forms

`python -m sidlifter.flowcmp OUT TUNE` checks the effect of branch scheduling.
It emits the same factored blocks twice with explicit temporaries and no
function outlining. One schedule uses labels and gotos, the other uses
structured control. It compares every graph and state-machine edge by source,
destination and kind. The schedule override exists only in this diagnostic.

`--against split` checks compilation boundaries with the production emitter
settings. It compiles the player and host as separate units and as one file
with the host definitions last. The comparison reports both PRG sizes.
For graph extraction the host analysis exposes constant byte scalars as
loads so Clang can retain their uses even when it sees the definition.

## Graph

Graphviz lays out acyclic dependencies from left to right. When feedback joins
multiple nodes in a strongly connected component, the renderer uses Graphviz’s
multilevel force-directed layout (`sfdp`). It retains each directed edge and
its dependency style in the DOT and SVG files. Straight edges between the same
endpoints can overlap in the rendered view.

`irmodule.lower(..., passes=True)` lowers the `.c` at `-O0` with names and line tables
(translation units each, linked into one module by `llvm-link`, `LLVM_LINK`, e.g. `llvm-link-22`);
`irflow.sroa` promotes locals so each C read is one `load`. `irflow.Flow` records per load,
store, call and conditional branch (`br`, `switch`) the loads, arguments and returns its
value, address or condition derives from (arguments and returns followed through every
call). Nodes:

- **cell**: a global plus constant offset, its index dropped, named by original address
  (`$1063`) or symbol (`cgen_ptr+4`); a cell some store writes.
  A pointer loaded from a constant pointer table into one span (a per-voice table, `K4 =
  {C1, C1 + 0x88, ...}`) is that span, its element dropped like an index. A pointer
  parameter is the cell every call passes it, else the one global they all point into
  (to a fixpoint over parameters passed on), so outlining a read through a pointer keeps its
  cell.
- **song**: a cell no store writes; a read through a pointer is `Cj[...]` of its address
  cells.
- **sid**: the register of an `io_write` (`SID+$05`), its voice index dropped.

Edges: **value** (solid) from what a stored or written value derives from, **address**
(dashed) from what its address derives from, **control** (dotted) from what the condition of
a branch it runs under derives from.

Control dependence (`irflow.Gates`) is per function from post-dominators (Ferrante,
Ottenstein and Warren): block B depends on branch block A when B post-dominates a successor
of A but not A, computed as the post-dominance frontier (`networkx.dominance_frontiers` on
the reversed CFG from a virtual exit joined to every `ret` block; a block ending in a
noreturn `trap` reaches no exit, so the lift's bounds checks gate nothing). Dependence is
taken transitively (the iterated frontier), so a nested branch's stores are also under the
outer branch.

Control analysis summarizes callees before callers. Each summary records the effects
required on every returning path and the branches deciding each effect. At a join,
a target is required only when all returning alternatives require it. A branch
decides the target when some returning alternatives require it and others can avoid it.
A nested decision contributes its own branches and the caller's enclosing gates
only if the remainder of the caller can avoid the same target. This accounts for
multiple calls to one helper while retaining a single identity per store or SID write.
Recursive calls and disconnected control flow that needs separate contexts use
explicit expansion.

A loop's exit test gates
its body and latch, and the header is control dependent on itself; the test gates no store
of its own, so a counter stored in the latch has a control self-loop and nothing more.
Only branches in the functions the entries reach count.

## State machines (`flowsegment.segment`)

1. **Play only** (`entries=["cgen_play"]`): what the functions play reaches read, store
   and write.
2. **Def-use webs** (`split=True`, `irflow.Webs`): reaching definitions per function,
   each call applying its callee's summary (the stores reaching its exit per cell,
   computed once per function); live-in values of a callee are those at its call sites,
   play's are kept from earlier calls. A cell whose stores and loads form separate webs is
   a node per web, `cell@line` of its store; the web kept between calls keeps the cell's
   name. This splits scratch cells (SID-Wizard's `$02/$03`, reused as a pointer to every
   table) that otherwise tie unrelated reads into one cycle.
3. **Register cells** (`registers`): the `rvN` globals the lift passes registers between
   functions in are contracted, each source feeding each target by the kind of the path
   through it: control if either edge is control, else address if either is, else value.
   Parallel edges of different kinds stay apart, so a control path never replaces a value
   edge.
4. **Machines** (`machines`): every cell outside a value or address cycle is contracted the
   same way (a control self-loop makes no machine). What stays is a state machine: a cell
   holding a value derived from its own (a position, counter, phase), with the song tables
   and SID registers; a condition read through a contracted cell becomes a control edge
   from that cell's sources.
5. **Classes** (`classes`, `quotient`): signatures by dynamic programming over the
   condensation (strongly connected components in topological order): back from the SID
   registers (a register by its offset in its voice, `voice+0..6`, filter and volume by
   address), then forward from the sources, over value and address edges; each component's
   signature is then refined by the signatures its control edges come from and go to (by
   kind), so per-voice copies gating the same registers of their voices still merge. Nodes
   with equal signatures are one node (`a, b (x2)`): per-voice code copies, pointer table
   halves, patch sites of one pointer.
6. **Roles** (`roles`): each machine by its value and address edges: a `sequencer` indexes
   song tables and it or its rows set another table machine, a `program` indexes song
   tables otherwise, a `modulator` feeds registers from its own value, a `timer` feeds only
   machines, a `flag` feeds neither (its outgoing edges are control only, or none). With
   the register groups it drives (`freq`, `pulse`, `control`, `adsr`, `cutoff`,
   `resonance`, `volume`), and by its control edges the register groups and machines it
   gates: `(role, groups, tables, gated groups, gated machines)`.

## Input conditioning

The graphs need a lift with no residual `rd`/`wr`/`codechk` on play's path and play's song
pointers as variables. With deity-informant 0.28.2 no family's generated C is edited by
hand; Soundmonitor's input is a PSID tune and Blackbird is not done.

| Family | Tune | Conditioning | Lift issue |
|---|---|---|---|
| GoatTracker V2 | `DEMOS/0-9/10_Orbyte.sid` | none | |
| defMON | `DEMOS/A-F/Fading_Lights.sid` | none | |
| DMC | `DEMOS/0-9/2Pac_Intro.sid` | none | |
| JCH NewPlayer | `DEMOS/0-9/1st_Chaff.sid` | none | |
| Future Composer | `MUSICIANS/A/A-Man/Future_Composer_4-Demo_07.sid` | none | |
| SID-Wizard 1.x | `fixtures/Emomyst.sid` | none | |
| Music Assembler | `DEMOS/0-9/7_Years.sid` | none | |
| Soundmonitor | `DEMOS/0-9/1988_Carat_tune_1.sid` | PSID tune | RSID rejected (sidlifter #46) |
| Blackbird | `MUSICIANS/F/Freqvibez/Arhymetriarchy.sid` | not done | SMC jump target set in play (deity #456) |

- **Soundmonitor**: RSID files do not lift; a PSID tune of the same player is used.
- **Blackbird**: its `JMP`/`RTS` at `$12EB` and its target are written by the decompressor
  during play; only target `$1018` is lifted, `$1043` traps. Conditioning would translate
  that path by hand and bound the decompressor's `wr` stores to its unpack buffers.

## Machines by family

Roles per family (`build/flow/<family>/row.json`, `roles`), all traces exact over the song:

| Family | sequencer | program | modulator | timer | flag |
|---|---|---|---|---|---|
| GoatTracker V2 | 1 | 2 | 3 | 0 | 4 |
| defMON | 4 | 1 | 7 | 2 | 4 |
| DMC | 2 | 4 | 9 | 3 | 9 |
| JCH NewPlayer | 1 | 5 | 4 | 2 | 5 |
| Future Composer | 1 | 4 | 7 | 1 | 7 |
| SID-Wizard | 4 | 4 | 7 | 4 | 6 |
| Music Assembler | 2 | 3 | 8 | 2 | 9 |
| Soundmonitor | 1 | 2 | 4 | 1 | 4 |

Each machine keeps its role from value and address edges; control only splits classes that
merged by value alone, such as unrelated flags feeding nothing (DMC's `$1035, $171A, $1768
+3`, Music Assembler's `$1090, $10DD, $10E0 +2`) or a pair gating different machines
(defMON's pattern position `$1186`/`$1187`).

The trackers' own terms, by the tables a machine indexes and the registers it drives:

- **Score** (sequencer, all groups): the orderlist and pattern positions per voice; a row
  restarts the instrument's programs and modulators. GoatTracker's is one component of 22
  cells (orderlist, pattern, instrument and wavetable positions restart each other within
  a voice); SID-Wizard's 17. defMON's is its orderlist (`$10EB/$1C00`) and pattern
  position (`$1186/$1187`, reached through its per-voice pointer table), whose rows
  restart the sidtab programs.
- **Wave/arpeggio program** (freq, control): GoatTracker's wavetable (inside the score
  component), SID-Wizard's WF-ARP table position (`$103D`), JCH's and DMC's wave tables.
- **Pulse program** (pulse): GoatTracker's pulsetable (`$1293`), SID-Wizard's PW table
  (`$103E`), DMC `$1762`.
- **Filter program** (cutoff, resonance, volume): GoatTracker's filtertable (`$104E`),
  SID-Wizard's filter table (`$15D6`), DMC `$1719`.
- **Modulators**: the frequency (vibrato, slide, portamento), pulse width (pulse sweep),
  cutoff (filter sweep), resonance/routing and volume registers each program or score row
  sets and steps. Every family has freq, pulse and cutoff modulators except GoatTracker,
  whose frequency steps inside the score component.
- **Timers**: counters feeding other machines (SID-Wizard `$1064-$1068` per voice, which
  gate its score pointers `$1024/$1025`; Music Assembler `$1141`, whose bits gate adsr,
  control, cutoff and freq and every score and program position). Soundmonitor's `$00AB`,
  JCH's `$1580/$1583`, Future Composer's `$217F` and DMC's `$1726/$1792/$1795` gate
  nothing.
- **Flags** (and timers), by what they gate (`row.json` roles, gated groups and machines):
  - GoatTracker: `$12A6`, the per-voice tick counter (decremented, reloaded from `$12A5`),
    gates adsr, control, freq and pulse and the score, pulse and filter programs; `$1294`
    the pulse table position, `$1052` the filter table position and resonance and volume,
    `$127D` the score component.
  - defMON: `$10D8`, an `RTS` code byte patched during play, gates adsr, control, cutoff,
    freq and volume and nearly every machine; `$12E0` the same groups; `$114A` freq and the
    pattern positions; timer `$10D9` freq and the orderlist and pattern positions.
  - DMC: `$1718`, the tempo counter (counted down, reloaded from the speed `$1716`), and
    `$173B`, the per-voice duration counter, gate every group and nearly every machine;
    `$1786` control, freq and pulse; `$1035/$1771` control and freq; `$1768/$176B/$176E`
    gate each other.
  - JCH: `$153E` and `$1547` (a counter reloaded from `$154A`) per voice gate every group
    but volume and nearly every machine; `$1565` control only.
  - Future Composer: `$2173` (compared with `$211D`) and `$2127` (per voice, compared with
    `$1AF8`) gate every group; `$2176`, a per-voice countdown, adsr, control, freq and
    pulse.
  - SID-Wizard: `$1039`, `$103A` and `$10A4` (per voice) gate every group and nearly every
    machine; `$102A` pulse and the PW table, `$103F` freq and the WF-ARP table, `$15DD`
    cutoff and the filter table.
  - Music Assembler: `$1090`, the tempo counter (reloaded with 2, choosing between its two
    play paths), and `$108A` gate every group but volume and nearly every machine; `$1296`
    cutoff, `$12B9` freq.
  - Soundmonitor: `$CD80` gates every group; `$CD9E/$CD9F` cutoff, `$CDBB` volume.

SID-Wizard's further sequencers (`$103C`, `$103D`, `$107D`) read the song through
pointers (`$02/$03`, the relocated pointers) whose rows set other table positions;
GoatTracker indexes its tables by per-voice registers.

## Common definition

A player is per-voice instances of one pipeline plus global machines:

    score --row--> programs (wave/arp, pulse, filter) --> modulators --> SID
      ^                                                      ^
    timers (tempo, duration)                    flags (control only, dotted)

A **machine** is a cell (or component of cells) kept between play calls whose next value
derives from its own. It has:

- **state**: its cells, one per voice where the player indexes by voice;
- **table**: the song table its state indexes, if any (score and programs);
- **step**: how it derives its next value from its own (advance a position, count, add a
  delta);
- **restart**: the machines and song reads that overwrite its state (a score row restarts
  programs and modulators; a program row restarts modulators);
- **outputs**: the register groups (`freq`, `pulse`, `control`, `adsr`, `cutoff`,
  `resonance`, `volume`) and machines it feeds.

Its role follows from whether it indexes a table, whether it or its rows set another
table machine, and whether it feeds registers (`flowsegment.roles`). All eight families fit; they differ in how many machines share a
component (GoatTracker's score holds its wavetable), and whether tables are reached by index or pointer (SID-Wizard).

## Next

- Drop each conditioning step as its issue closes.
- Restart edges from the score explicitly, so each program and modulator names the score
  row field that restarts it (the control edges from song nodes already show which score
  bytes a branch tests).
- Hard restart, arpeggio and transposition are not machines of their own here: a hard
  restart is a delay or a toggle gating adsr and control, an arpeggio a program or a clock
  gating frequency, a transposition a value no call derives from its own.

## Executable machines

Use a single generated translation unit with its same-stem header, or pass a PSID
to lift and verify its default song. A family name selects the corresponding
`condition.FAMILIES` input. Set `HVSC` to the directory containing
`DOCUMENTS/Songlengths.md5` and the collection.

    python -m sidlifter.machines build/set build/player/gen.c
    python -m sidlifter.machines build/gt goattracker
    python -m sidlifter.machines build/dm defmon
    python -m sidlifter.machines build/command tunes/commando/build/ref.sid --frames 23618
    python -m sidlifter.machines build/second build/variant/gen.c --same-player build/set/machines.json

Use `--frames` for a known duration when the default song has no documented
length. A PSID run uses a bounded lift of the original paths. For a volatile
load such as Future Composer's BIT of the border register, the lift retains
runtime guards. The trace check covers the requested calls and the device
responses of that run. It provides no guarantee for other inputs.

### Reading machines.json

* `families` gives the state cells, dimensions of promoted voice arrays,
  indexed tables, register groups, control gates and gated machines. The
  graph keeps a table distinct from its position even if a row reloads that
  position and places both in the same strongly connected component.
* `steps` lists transitions and the fields used to access state. Match an
  operation by step name and site number in `machines.c`. A transition
  reports its destination, data and index sources, controlling cells by
  function, lexical conditions and the original statement location.
  A `step` advances a cell by arithmetic on its prior value, a `load`
  uses a song table, a `restart` replaces state, a `modulate` combines
  the prior value with another input, an `update` covers other feedback
  and a `write` emits I/O. These describe the evidence at the store.
* `effects` counts nonlocal stores and device writes reached from play.
  A state store belongs to its family. A temporary follows its def-use web
  to the first machine consumers. SID outputs follow direct drivers, then
  value and index dependencies, with a preference for modulators and
  programs. If these do not determine a driver, the score and then the
  controlling state supply candidates. Operations with several
  candidates have an explicit shared step keyed by the complete set of
  family IDs. They execute once. Counts distinguish individual, shared and
  scheduler effects. An unsupported embedded effect fails extraction.
* `order` gives a static dependency DAG for each run of consecutive
  transitions in one compound statement. Pass `--order` to include it
  in the command's JSON output. Each `owner:site` refers to a step in
  `steps`. An edge `[before, after, objects]` orders a write against
  a later read or write, or a read against the next write. The analysis
  tracks the last writer and outstanding readers per declared object,
  treating a whole array as one object. Each layer contains transitions
  enabled together once all previous layers have executed. This gives
  one representative of the equivalent orders without enumerating them.
  Each layer and the edge list are sorted by stable transition IDs.
  Runs have independent local numbering and no implied order across
  control paths. Scheduler statements always split runs. `barriers`
  explains excluded transitions, including device calls, indirect
  accesses and macro expansions that may hide song reads. The proof
  concerns direct storage in generated C. It uses no sampled trace and
  never changes the emitted scheduler or the ordered replay checks.
* `scheduler` lists the other statements by function, line, column and
  Clang kind, including local calculations and control flow. Each has
  a set of candidate machines. Before promoting locals, the analysis
  follows SSA producers, reaching stack-slot stores along predecessors,
  actual and formal parameters, returns and control dependence. It
  propagates sets over the condensation of that dependency graph. A
  control transfer without a produced value uses its controlling branch.
  The same local can supply different machines at different stores.
  `reads` links
  IR read locations to the families using the value, index or guard.
  `--same-player` compares the complete structural report. Table contents
  in the header are excluded. Packed offsets resolve through each original
  range. Empty views have no storage at the placeholder offset, so static
  analysis keeps them separate. Indexed song objects use their header
  symbols, with the song-specific addresses in `trace.json` under
  `objects` and aliases joined by `|`. A differently specialized lift, relocated
  cell or changed source layout can give a different report.
* `statements` counts individual, shared and unknown sites. `assigned`
  counts individual and explicit shared sets once each. `total` adds
  unknowns. Each outlined effect counts once, even in a comma condition.
  Remaining declarations, control statements and expressions count at
  their scheduler positions. Empty statements, block delimiters and labels
  are excluded. A scheduler position without dataflow evidence stays unknown.

### Execution and comparison

The original call tree schedules each step at its expression, preserving
short-circuiting, conditionals and loops. A step takes the site and a union
of typed references to the locals at that site. Its state struct points into the generated
storage, including the original per-voice arrays. Shared region views and
patched bytes retain their aliases and their header initializers.

For a PSID the tool builds `machines.prg` with the C64 driver. It checks
both native versions with the [event log](eventlog.md), comparing every
logged song read and SID write in order, including their interleaving.
Native and C64 SID writes must match the reference PSID under the lift's
overrun rule. A successful check writes `trace.json`. The total includes
init writes, while the per-owner counts cover play. Each event counts once
at the executing step or the dependencies of a scheduled read. A read
without a demonstrated machine dependency is reported under `scheduler`.
A play write outside a step fails the check. The trace also maps promoted
variables to original addresses for comparison to the hand-written C.

### Comparing the hand players

The correspondence is by state and SID group. A hand routine may advance
several machines and a shared output may consume several state cells.

| Player | Hand routines in `tunes/*/src` | Operations to locate in the machine report |
|---|---|---|
| Automatas | `arranger`, `rows`, `programs`, `pitch_pulse` | Row fetches and restarts, then frequency and pulse modulation |
| Commando | `newnote`, `effects`, `putfreq` | Instrument loads, mutable pulse width and the two frequency outputs |
| Emomyst | `wf_arp`, `pw_prg`, `filter_prg`, `vib_slide` | Indexed waveform, pulse and filter tables and pitch feedback |
| Ghouls | `read_pattern`, `vibrato`, `pulse_sweep`, `filter_sweep` | Per-voice position and sweep cells, separate filter control |
| Incoherent | `read_row`, `wave_step`, `pulse_step`, `filter_step`, `write_regs` | Program steps and their buffered SID writes, including the waveform and gate sharing control |

### Tracker correspondence for executable steps

In the default GoatTracker example, the score position at `$127C`
addresses pattern data at `$1419`. The executable graph separates the
wavetable (`$1291`, frequency and control), pulse program (`$1293`, pulse)
and filter program (`S_4B`, cutoff, resonance and volume). The
`sid_v_state1_f00` gate has three instances and gates all three programs
and the score. This split uses promoted state and the bounded default
song. The whole-player graph above groups more of the wavetable with
the score.

For defMON, `V1_f3C` and `V2_f0F` are the sequencers. The first indexes
objects `O0_0` and `O0_1` at `$1F00` and `$1F09`, and the second at `$1800` and `$1900`. The timer `S_F8`
gates both, while `V0_f05` gates the two pulse modulators `V0_f0A`
and `V0_f0C`. The latter three arrays all have three entries. An array
extent is a count of stored elements, which can also include multiple
elements per voice.

### Full-duration checks

The eight family examples and the five hand-player inputs share
Emomyst. Each row uses the documented default song length, except
assembled Commando which uses two loops. Both native event logs matched
in order, including interleaving. Native and C64 SID writes matched the
reference on every row. Every logged play read and write had one owner,
including explicit shared steps. Reads are logged song bytes during play.
Writes include initialization.

| Player | Calls | Reads | Writes | Individual | Shared | Unknown | Assigned / total |
|---|---:|---:|---:|---:|---:|---:|---:|
| GoatTracker | 3860 | 43755 | 65346 | 76 | 139 | 3 | 215/218 (98.6%) |
| defMON | 11830 | 140178 | 283948 | 77 | 298 | 6 | 375/381 (98.4%) |
| DMC | 10376 | 220948 | 169847 | 75 | 160 | 3 | 235/238 (98.7%) |
| JCH | 2306 | 70107 | 49465 | 119 | 151 | 2 | 270/272 (99.3%) |
| Future Composer | 3860 | 144311 | 73820 | 148 | 256 | 6 | 404/410 (98.5%) |
| SID-Wizard (Emomyst) | 5564 | 174637 | 102677 | 234 | 324 | 10 | 558/568 (98.2%) |
| Music Assembler | 8449 | 163392 | 103051 | 75 | 133 | 1 | 208/209 (99.5%) |
| Soundmonitor | 2052 | 21835 | 19184 | 120 | 382 | 30 | 502/532 (94.4%) |
| Automatas | 129522 | 1973397 | 3108556 | 80 | 200 | 1 | 280/281 (99.6%) |
| Commando | 23618 | 507786 | 267006 | 50 | 153 | 4 | 203/207 (98.1%) |
| Ghouls | 12996 | 7730 | 86306 | 171 | 482 | 20 | 653/673 (97.0%) |
| Incoherent | 13083 | 251097 | 313972 | 104 | 308 | 6 | 412/418 (98.6%) |

GoatTracker leaves two initialization stores and an unused input cast
unassigned. defMON leaves five breaks and an unused input cast.
Soundmonitor leaves 16 stores and 14 other statements, including branches
and trap calls. Unassigned operations still execute at their source sites.

For a data-only check, toggling bit 4 of GoatTracker's five instrument
bytes at `$1361–$1365` changed 676 write values across the three
sustain/release registers. Both versions produced byte-identical
`machines.json` files over 3,860 calls.

Setting the Ghouls PSID start song to 7 instead of 1 selects another tune
with the same player. At 12,996 calls for each, the two independent
lifts produced byte-identical `machines.json` files. Both songs matched
their own native and C64 reference traces, with 86,306 writes for song 1
and 101,237 for song 7. This covers the documented 8,577 calls for song 7
and repeats playback to the comparison horizon.

## Guarded updates

Run on a generated player or a [reading copy](readability.md#mutable-locals-and-musical-arithmetic)
with its matching header.

    python -m sidlifter.stategraph out/readability/reading/automatas.c out/guards
    dot -Tsvg out/guards/state.dot -o out/guards/state.svg

The entry defaults to `cgen_play`. Use `--entry play` for a different root.
For large graphs, choose a `cell` spelling and a bound `lane` from
`state.json` and rerun with e.g. `--cell 'slots[i]' --lane 0`. The filters
apply to DOT only. The JSON keeps all groups and unresolved cursor evidence.

`machines` in `state.json` maps each cell to its
[role](readability.md#cell-machines), transition counts, values and state
names. DOT cluster titles carry the role in brackets.

Each group in `state` identifies one storage declaration and lane. An
`updates` witness needs a path from the entry through the incoming read to
the store without an intervening write, and a path onwards to return.
Later stores can overwrite that result. The cursor inventory retains its
stricter requirement that the advance itself can reach the next invocation.
Array lanes must bind to constants through direct calls.

Start at `graphs[0].start`. At each vertex, follow a guard's `arms` or a
write's `next` vertices. A call's `callee` indexes another graph in the
same group. Resume at the calling vertex's `next` after the helper exits.
This shares helper bodies while keeping distinct return paths. Each
group's `effects` counts static write sites by kind in these graphs.
A site in a loop counts once, regardless of execution count.

In DOT, diamonds show decisions between successive effects. Dashed edges
enter helpers and dotted edges show where to resume. A hold marks an
early exit without a preceding write or call affecting this cell. Shared
exits can appear as returns. The root exit leads to the next tick.
Equivalent lane graphs share a cluster. A recognized short-circuit update
has a bypass edge, a separate write and a trailing predicate. A saved
post-decrement in a declaration remains a single step. Red boxes mark
unresolved writes such as a potentially aliasing subscript.

| Label | Evidence |
|---|---|
| cursor | Update with an indexed access witness |
| countdown | Byte decrement followed by a test for zero or a saved byte tested for one |
| reload | Replacement reachable on expiry and excluded on the waiting edge |
| restart | Constant store, with an immediate retry shown when the cursor returns to a lookup |
| terminate | Sentinel store whose value bypasses consumption on a later entry |
| redirect | Cursor replaced by a lookup through that cursor |
| load, replace | Direct indexed load or another assignment |
| step | Fixed additive stride |
| accumulate | Addition or subtraction using prior state |
| cyclic | Additive feedback with a low-bit mask or positive constant modulus |
| select | A test of incoming state selects a constant store to the same cell |

These are structural witnesses. The graph can include infeasible paths,
and calls through pointers or aliased writes can hide effects. It does
not establish a complete transition relation or change execution order.
Use the executable machine checks for ordered replay.
