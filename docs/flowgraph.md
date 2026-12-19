# Value-flow graphs and state machines

How the song bytes and state of a generated `.c` become SID writes, as a graph per player
family, and the state machines under it. Tools: `tools/irflow.py` (value flow of the LLVM
IR), `tools/flowgraph.py` (graph), `tools/flowsegment.py` (state machines),
`tools/condition.py` (lift, hand conditioning, trace check and graphs per family).

    python tools/condition.py [family ...]        # build/flow/<family>/{gen_*.c,graph.*,machines.*,row.json}
    python tools/flowgraph.py PSID OUT            # whole-program graph of a lift
    python tools/flowsegment.py OUT GEN.c         # play's state machines of a (conditioned) .c
    python tools/flowsegment.py OUT GEN_*.c --header GEN.h  # of translation units

All need `CLANG` (clang 22 with the llvm-mos-compatible IR, e.g. `../bin/clang22`), `LLVM_LINK` (its
`llvm-link`) for translation units, `CC`
(`mos-c64-clang`) for the trace check, `dot`, and `HVSC` (default
`/scratch/datasets/hvsc/C64Music`).

## Graph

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

Control dependence (`irflow.gating`) is per function from post-dominators (Ferrante,
Ottenstein and Warren): block B depends on branch block A when B post-dominates a successor
of A but not A, computed as the post-dominance frontier (`networkx.dominance_frontiers` on
the reversed CFG from a virtual exit joined to every `ret` block; a block ending in a
noreturn `trap` reaches no exit, so the lift's bounds checks gate nothing). Dependence is
taken transitively (the iterated frontier), so a nested branch's stores are also under the
outer branch, as a callee's are: a call under a branch puts every store and `io_write` its
callee runs (transitively, once per function) under that branch. A loop's exit test gates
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

## Orbit source

    python tools/orbitflow.py PSID OUT [--song S] [--limit N] [--scope S] [--calls N]   # OUT.{dot,png,svg,json}

builds the same graph from the 6502, with no lift, and runs it through steps 3 to 6 above
(registers contracted, `machines`, `classes`, `quotient`, `roles`). Play runs on the reference
machine (`sidtrace.boot`, pysidtracker's `oracle.boot_flat`) and awhbitahl's
`components.learn` learns it:

- **calls**: those of the scope where one is asked ([scope.md](scope.md)): the song's
  documented length or a count given, else the calls to the first repeat of the whole state (`memo.orbit` over
  `memo.state_cells`), `--limit` where it stays open. The taints are learned over those
  calls. A closure's or the feed set's cycle is the first repeat of its columns of the
  trajectory where they keep that period to its end (`orbitflow.first_repeat`), else none;
  the report's `coverage` holds `calls`, `scope`, `repeated` and `feed_cycle`.
- **cell**: a persistent location (`learn`: read before written in some call, written in some
  call), so transient scratch such as SID-Wizard's `$02/$03` is not a node. Persistent
  registers (flags, X, Y) are contracted as the lift's register cells are.
- **song**: a constant location read by a load, one node per load instruction, named by its
  one base (`$185E[]`) or its pointer (`($02)@$16E6`, a `(zp),Y` at `$16E6`).
- **sid**: a SID register written.

Edges come from `components.explicit`, taints of data alone with constant loads as
`CONST + pc`: **value** from a cell's end-of-call `deps` and a SID register's `stored` (every
store's byte), **address** from `addressed` (per stored location) and the load sites, and
**control** from `gated`: the conditions of the branches each store to the location ran under,
transitively. Each edge keeps the taints behind it (`witness`). Stores are per location, so
one `STA $D400,X` serving three voices ties each voice's state to its own registers only;
the implicit part of `gated` (stores that did not happen) is per branch and can cross voices.

Each machine also gets its cycle `(preperiod, period)`: the closure cycles `cycles` measures
on a trajectory, refined to the machine's own cells (none where they do not repeat); whether it
is in the feed set (it decides an address or a branch) or only arithmetic (dashed); the voice
its registers share, reached through cells; each member's motion and the machine's shape; and
its tracker roles. Song tables are contracted in the drawing and counted on each machine.

### Shapes

A role says where a machine sits in the value flow; its **shape** says how its value moves.
Each member's trajectory over those calls gives its motion (`orbitflow.motion`): its
distinct values, changes, the most common signed step (mod 256, as -128 to 127) and the counts
of that step and of its negation, reversals of direction, the longest runs of one step and of
no change, and the other changes (resets) with the distinct values they set. The shape
(`orbitflow.shape`) is that of the member that changes most:

| Shape | Motion |
|---|---|
| `constant` | one value |
| `toggle` | two values |
| `oscillator` | the step's negation at least a quarter as often as the step, the two at least half the changes |
| `ramp` | the step at least half the changes, resets the rest |
| `latch` | set by jumps: none of the above |

A **counter** is a ramp by one.

### Tracker roles

Tracker roles (`orbitflow.tracker`) name what a machine does in the player, from its role, its
shape and its edges. The **score** is the tune's order positions and pattern rows (else its
sequencers, else its table machines) and, to a fixpoint, every counter gating it.

| Tracker role | Machine |
|---|---|
| order position | a cell of a machine with an address edge, a ramp stepping up, with a pattern row |
| pattern row | a table machine cell changing at least `ROWS` (4) times as often as an order position and, after each of its steps, at its least value (a program: falling no more often than the order position changes) or, for a sequencer, there or just jumped off its own step |
| program (groups) | a program, by the register groups its tables drive |
| tick | a counter gating the score and not reloaded from the score's tables; a timer or flag whose dependences are its own and which gates machines |
| row timer | a counter gating the score, reloaded from a song table a score machine indexes |
| delay | a counter gating registers or machines but not the score: vibrato and program step delays, gate and hard restart timers |
| clock | a ramp of a timer or flag that never resets or reverses: a frame counter |
| swing | a toggle or oscillator, not a modulator, setting a tick by value: alternating tempos |
| slide, vibrato | a frequency modulator that is a ramp, an oscillator |
| pulse sweep, filter sweep | a pulse or cutoff modulator that is a ramp or an oscillator |

A latch modulator that steps by one amount for `RUN` (4) calls in a row somewhere counts as an
oscillator where its step's negation is at least a quarter as common, else as a ramp: a
frequency set by notes and slid or vibrated between them.

SID-Wizard (`fixtures/Emomyst.sid`; 8084 calls, the feed set repeats at (1964, 6120)),
against the table above and against the IR route rerun with deity-informant 0.40.22:

| | sequencer | program | modulator | timer | flag |
|---|---|---|---|---|---|
| IR route, table above | 4 | 4 | 7 | 4 | 6 |
| IR route, rerun | 1 | 1 | 7 | 4 | 7 |
| orbit source | 3 | 4 | 11 | 0 | 8 |

- **Score**: the IR route's 17-cell component holds `$02/$03`, the scratch pointer every
  table is read through, which ties order, pattern and instrument positions together. With
  no scratch cell the orbit splits it: order position `$103B` (with `$1042/$1049`, the voices'
  copies), pattern row `$103C/$1043/$104A`, and the instrument component (`$1051-$1060`,
  `$1247`, the filter table position `$15D6` and the five table reads that close its cycle).
- **Programs**: WF-ARP `$103D` (control, freq) as the IR route has it, the PW table `$103E`
  (and its voice copies `$1045/$104C`, split off by different reached paths) and `$107D`
  (freq).
- **Timers**: `$1064/$1065` are reloaded from the song at every step, never from their own
  value, so they are not machines (the IR route's def-use webs keep a path from their old
  value); `$1066` feeds no machine by value or address over the reached paths, so it is a flag
  gating five machines; `$103C` is the pattern row.
- **Modulators** and **flags**: per-voice copies whose reached paths differ stay apart
  (`$102F` from `$1028/$1036`, `$1046` from `$103F/$104D`), which accounts for the extra
  modulators and flag; the rest are the IR route's by address (`$1202` resonance, `$121F`
  cutoff, where it names lifted state `S_1FF+0`, `S_21C+0`). `$1027`, `$1032`, `$1033` and
  `$121F` are arithmetic only (outside the feed set). `$10A4` (period 8) and `$103A`
  (period 6), each gating every group, are ticks; `$1039` is the row timer, `$1066` the
  vibrato delay and `$1068` its counter (a ramp, so a slide: see below).

## Survey

    python tools/orbitsurvey.py run OUT [-n N | --only FILE] [--seed S] [--jobs J] [--cpu S] [--memory GB] [--wall S]
    python tools/orbitsurvey.py summary OUT [--truth JSON]

`run` draws `tools/proofsurvey.py`'s seeded sample (stratified by format, play address, songs,
timing and size), runs each tune's start song through `orbitflow.observe`, `machine_graph`
and `report` in a contained process (`proofsurvey.confine`: its own CPUs, CPU seconds,
address space, a wall clock) and appends one JSON line per tune to `OUT/tunes.jsonl`
(report, compact machine graph, stage CPU seconds, or the outcome that stopped it); a rerun
skips the tunes already there. `summary` gives outcomes, roles, role by shape, tracker roles,
the machines with no tracker role by role, the per-voice copies left apart (machines in one
voice with a machine of the same role, register groups and shape in another voice of their
tune) and, given `--truth` (`{tune: {cell: [labels]}}`), each labelled cell some machine
holds against that machine's role, shape and tracker roles.

12,000 tunes (seed 0, 32 jobs of 2 CPUs, 300 CPU seconds, 6 GB and 900 seconds each), before
the shapes and the tracker roles above and after:

| Outcome | before | after |
|---|---|---|
| ok | 11,114 | 11,150 |
| play address zero | 673 | 673 |
| init: C64 BASIC | 119 | 119 |
| tool error (`projection` finding no period of an unrepeating closure) | 37 | 0 |
| timeout (CPU, in the orbit) | 29 | 30 |
| init does not return | 19 | 19 |
| a call ends at the cycle limit or a JAM | 4 | 4 |
| conflicts no persistent cell explains after relearning | 3 | 3 |
| crash (abort in the orbit) | 2 | 2 |

Roles (unchanged rules) over 241,612 machines: flag 37.3%, modulator 34.2%, program 21.7%,
sequencer 4.0%, timer 2.8%. Before, `flag`, the role of everything whose edges are control
only, was the catch-all, and 69.8% of machines had no tracker role (all modulators, 82.5% of
flags, 93.1% of timers). By shape the flags are ramps (64.8%), toggles (19.0%), oscillators
(8.7%), constants (6.2%) and latches (1.3%); a constant is a cell play rewrites unchanged.

| Tracker role | before (% machines) | after |
|---|---|---|
| none | 69.8 | 28.8 |
| program | 21.7 | 21.7 |
| delay | | 11.7 |
| pulse sweep | | 9.6 |
| tick | 2.4 | 6.3 |
| row timer | 4.3 | 5.8 |
| vibrato | | 5.6 |
| pattern row | 4.9 | 4.3 |
| slide | | 4.3 |
| order position | 3.6 | 3.8 |
| filter sweep | | 3.6 |
| clock | | 0.4 |
| swing | | 0.3 |

After, the machines with no tracker role are 36.3% of flags (toggles 14,555, oscillators 7,837,
constants 5,608, ramps gating nothing 3,547, latches 1,163), 32.8% of modulators, 47.3% of
sequencers and 78.6% of timers. Per-voice copies left apart, by role and register groups: 9,195
of 27,368 voiced machines before, 9,237 of 27,483 after (the graph is unchanged). Of 2,286 such
groups in the before survey, 1,545 differ in none of gated groups, gated machine count, table
count, feed membership or member count: their classes differ only through the classes of
their neighbours.

Cells labelled from the hand C (field addresses from each tune's generator and state struct)
and, for the families, from the cells this document names (GoatTracker's per-voice block is
`tunes/incoherent/gen_incoherent.py`'s at +$0613 in Orbyte, its filter at +$071B; JCH and
Future Composer name no cell's purpose, so have none): agreeing / labelled cells a machine
holds, with every label, then with only the labels the old vocabulary has (order position,
pattern row, program, tick, row timer):

| Tune | all labels, before | after | old labels, before | after |
|---|---|---|---|---|
| Commando | 1/25 | 20/25 | 1/10 | 9/10 |
| Automatas (defMON) | 0/15 | 14/15 | 0/1 | 0/1 |
| Incoherent Nightmare (GoatTracker V2) | 10/46 | 41/46 | 10/19 | 19/19 |
| Emomyst (SID-Wizard) | 18/47 | 38/47 | 18/22 | 21/22 |
| Ghouls'n'Ghosts | 10/49 | 40/49 | 10/18 | 18/18 |
| Orbyte (GoatTracker V2) | 8/27 | 25/27 | 8/18 | 17/18 |
| Fading Lights (defMON) | 1/2 | 2/2 | 1/2 | 2/2 |
| 2Pac Intro (DMC) | 4/7 | 7/7 | 4/7 | 7/7 |
| 7 Years (Music Assembler) | 1/1 | 1/1 | 1/1 | 1/1 |
| total | 53/219 | 188/219 | 53/98 | 94/98 |

The rules were refined against these tunes, so the agreement is not out of sample. What
disagrees:

- vibrato counters stepping one way (GoatTracker `$0CAC`, SID-Wizard `$1068`) are ramps and
  so slides: the trajectory of a phase counter and of a slid frequency differ only in range;
- counters seen with two values in the song (Ghouls' vibrato wait and hard restart counters)
  are toggles, and a counter reloaded beside a pattern read (SID-Wizard's arpeggio counters
  `$103F/$1046`) is a row timer;
- Commando's notes share a component with its pattern rows (`$145F` +11), so carry their
  tags; SID-Wizard's instrument component and `$107D` take pattern row and order position
  through the jump rule;
- Automatas' orderlist `$10EB` pairs with no pattern pointer: the pointers jump on other
  calls than its steps.

The orbit's tracker roles per family (machines, then per tracker role):

| Family | Tune | machines | order position | pattern row | program | tick | row timer | delay | slide | vibrato | pulse sweep | filter sweep | swing / clock | none |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| GoatTracker V2 | Orbyte | 15 | 1 | 1 | 4 | 2 | 1 | 2 | 0 | 0 | 1 | 1 | 0 / 0 | 3 |
| GoatTracker V2 | Incoherent Nightmare | 20 | 1 | 1 | 4 | 2 | 1 | 3 | 2 | 1 | 2 | 1 | 2 / 0 | 1 |
| defMON | Fading Lights | 18 | 1 | 1 | 4 | 0 | 1 | 3 | 0 | 0 | 2 | 2 | 0 / 0 | 5 |
| defMON | Automatas | 23 | 0 | 0 | 1 | 0 | 2 | 4 | 2 | 0 | 2 | 2 | 0 / 1 | 9 |
| DMC | 2Pac Intro | 22 | 2 | 2 | 4 | 4 | 1 | 3 | 1 | 0 | 2 | 0 | 0 / 0 | 7 |
| JCH NewPlayer | 1st Chaff | 16 | 1 | 1 | 4 | 2 | 0 | 0 | 0 | 0 | 4 | 0 | 0 / 0 | 5 |
| Future Composer | Demo 07 | 17 | 1 | 1 | 7 | 1 | 3 | 1 | 0 | 0 | 2 | 1 | 0 / 0 | 2 |
| SID-Wizard | Emomyst | 26 | 2 | 2 | 4 | 3 | 3 | 2 | 2 | 2 | 2 | 0 | 0 / 0 | 5 |
| Music Assembler | 7 Years | 26 | 1 | 1 | 6 | 1 | 0 | 3 | 0 | 1 | 4 | 1 | 0 / 0 | 10 |
| Soundmonitor | 1988 Carat 1 | 24 | 1 | 2 | 5 | 1 | 0 | 5 | 1 | 1 | 2 | 2 | 0 / 0 | 6 |
| Rob Hubbard | Commando | 13 | 2 | 1 | 1 | 1 | 1 | 0 | 3 | 1 | 3 | 0 | 0 / 1 | 1 |
| Tim Follin | Ghouls'n'Ghosts | 50 | 3 | 3 | 3 | 0 | 6 | 7 | 1 | 5 | 6 | 1 | 0 / 0 | 18 |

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
| Soundmonitor | `DEMOS/0-9/1988_Carat_tune_1.sid` | PSID tune | RSID rejected (gravity-inversion #46) |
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
- Tell a vibrato phase counter from a slid frequency, and a counter seen with two values
  from a flag, by more than one trajectory (other songs of the tune).
- Merge per-voice copies whose classes differ only through their neighbours'.
- Hard restart, arpeggio and transposition are not machines of their own here: a hard
  restart is a delay or a toggle gating adsr and control, an arpeggio a program or a clock
  gating frequency, a transposition a value no call derives from its own.
