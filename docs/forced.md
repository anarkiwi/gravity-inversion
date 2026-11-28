# Forcing

`tools/forced.py PSID... [--json PATH]` finds the code of play that a song never runs.

Play's verified jennings certificate (`jennings.coverage.certificate`, per song state) gives its
conditional branches that go one way: those that never fall through, to however many targets a
stored operand gives them, or never branch (`forced.gaps`). For each, play is run to a call that reaches the branch, stopped
there, resumed at the successor never taken and run to the call's return. One-way branches in
the code that exposes are forced the same way within that call, to a fixed point. A branch is
forced from the first song state whose certificate has it one-way.

A forced run is dropped where the call does not return or breaks the run rule
(`forced.Code`), which patched runs share:

- every byte of every instruction it runs lies in the PSID image and is not song data (loaded
  by play, never stored, no instruction's);
- no instruction it runs starts at a byte inside another instruction that it, the
  certificates or the runs already kept run (overlapping instructions). The extent of an
  instruction is its opcode's length; an instruction whose opcode byte play stores has no
  fixed extent and is left out, while one whose operand play rewrites is still one
  instruction at one start. Overlaps the certificates already show stand, so a `BIT` skip
  the song runs both ways is kept, but one entry of it reached only by a forced or patched
  run is not.

### Hardware reads

A load of I/O (`$D000-$DFFF`, `forced.IO`: the VIC, the SID, colour RAM, the CIAs) is an
external input: its value is any byte, supplied from outside, neither memory nor by itself a
reason to refuse a tune. `forced.proven` certifies with that range as jennings' `inputs`:
`verify` makes each load of it again with every other byte and checks that nothing but
hardware writes changes. A certificate has one of three hardware outcomes
(`forced.hardware`), in every report built on it:

| `hardware` | Meaning |
|---|---|
| `none` | play loads no I/O |
| `independent` | play loads I/O, `reads` its `[pc, address]` sites, and each value reaches only hardware writes: the certificate holds for every input value |
| `dependent` | refused (`forced.Dependent`): `dependent` lists each read site jennings shows steering more, with its `register` (mirrors alike), jennings' `change` and `detail`, and what it `steers`: a `branch` (another edge), an `access` (another address, a table index), a `state cell` (a register or byte held otherwise where its window ends), or the call ending otherwise |

A read-modify-write of a register (`INC $D020`) loads and stores the same address: the value
goes back to hardware only, so it is independent. jennings holds the registers and flags at
play's return (A aside) as state, so a read whose flags reach the return (`LDA $DC04`,
`STA $D400`, `RTS`) is reported dependent (`Z holds otherwise`) even where no call reads them
before setting them; the tests mark that case as expected to fail. A verdict that assumes any location holds
what flat RAM holds (`Verdict.assumed`) is refused, naming them. A refused tune's report holds
`uncertified`, the reason; walkback and the ledger then run from plain calls.

A forced run shows which instructions and edges the player has. Its data accesses are not facts
about any song.

| Report key | Meaning |
|---|---|
| `instructions`, `one_way` | counts from the certificates alone, then with the forced runs |
| `forced_edges` | `[pc, next]` edges the forced runs add to the certificates' |
| `strays` | `[branch, other]` of the forced branches whose run was dropped |
| `left` | branches still one-way |
| `runs`, `seconds` | forced runs kept and the time forcing took, the certificates excluded |
| `certify` | per song state, the calls its certificate covers, the seconds certifying took and its I/O `reads` |
| `hardware`, `reads`, `dependent` | the [hardware outcome](#hardware-reads); a refused tune has `uncertified`, the reason |

## Walking back

`tools/walkback.py PSID... [--json PATH] [--images DIR] [--jobs N]` turns each guard into a change
to song data and runs the real player, unforced, on the changed post-init state.

Guards are the one-way branches the unforced runs show, branches and jumps whose operand bytes
play stores, `JMP (ind)`, and returns to an address no `JSR` pushed. Each is walked back from its
first runs in the first call that runs it, through per-instruction data flow
(`jennings.dataflow.flow` over a native trace of the call, `tools/pcode.py`): from the flag,
operand, pointer or pulled bytes deciding where it goes, to the instruction setting each, its
inputs, the loads, and the song-data byte loaded. A state cell play stores is followed to its
last store, in an earlier call where needed. Loaded values are followed before their
addresses; for a computed transfer an indexed table's index comes first.

A computed transfer is walked to the byte that selects its target, never to the table of
targets. Its roots are the bytes its target is made of: a branch's or jump's operand that play
stores, the pointer a `JMP (ind)` reads, the bytes an `RTS` pulls. A byte the walk reaches from
a root through value inputs alone (each hop's input among the values its instruction computes
the output from, none among the addresses it loads from) is a transfer target the player
loads: it is not patched, its load site is reported in `targets`, and the walk goes on through
the load's address inputs (the index, the pointer) to the byte selecting the entry. A byte
reached across any address input is a selector and is patched as song data.

The values of that byte that send the guard elsewhere are read off the instructions: their P-Code
(deity-informant's lift) is evaluated over the byte's 256 values along the walk, other inputs as
seen. An indexed table is read only within the run of bytes around its seen entry that are
neither code nor stored. One value per new successor is kept: the one sending the fewest branches
between the load and the guard (those whose flag is computed from the byte) the other way, then
the nearest the byte's own.

Each change is written to the post-init image and play run, unforced, to `WINDOW` calls past the
guard's call. A run is rejected where a call does not return or breaks the run rule. A run that adds edges is kept as a new base: its guards are walked in turn
and its changes compose with later ones, to the fixed point.

### Inputs

Forced, patched and entry runs answer every I/O read from `forced.Inputs` (through jennings'
`subscribe_to_read`). Reads are counted per register (`forced.register`: the VIC's mirrored
every `$40`, the SID's every `$20`, each CIA's every `$10`) from a run's first call; the k-th
read of a register returns the base's script value for `(register, k)`, and without one the
post-init image's byte at the register. A walk that ends at an
input read sets that read's value as it would a song byte's, read off the instructions, and the
kept patch records it as a script entry beside its memory changes.

A tune without a certificate (one dependent on input among them) is walked from `PLAIN`
plain calls of each song state (the same facts a certificate gives: edges, first calls, song
data) and not forced; its report says why in `uncertified`.

A guard the walk leaves open is reported with the hop it stopped at and why: a constant the player
stores (also for a branch whose operand walks to song data while its flag is a constant: a
branch used as a jump), no song data feeding it (a register or the stack at play's entry, a cell only init sets,
player code), a transfer target the player loads with no selector behind it, two song bytes
at once, no value of the byte changing it, a rejected run, or kept runs leaving it one-way.

| Report key | Meaning |
|---|---|
| `instructions` | counts from the certificates, with forcing, with the kept patched runs, and all |
| `uncertified` | why play has no certificate, where it has none |
| `hardware`, `reads`, `dependent` | the [hardware outcome](#hardware-reads) |
| `patches` | per kept run, its guard, `[address, old, new]` changes, `[register, k, old, new]` input script, calls and new edges |
| `patched_edges` | `[pc, next]` edges the kept runs add to the certificates' |
| `executed` | the instructions any of them runs |
| `targets` | load sites of the transfer targets the walks reached |
| `unresolved` | guards still open: the hop (`call`, `pc`, `loc`) and `reason` |
| `seconds` | the certificates, forcing, walking and the patched runs |

`--images DIR` writes each tune's kept patched images (each a whole address space) to `DIR/<tune>.npz`.
`--hops PC` prints the walk of guard `PC` from the first base that runs it, at the search's
fixed point (`walkback.explain`): each root, the song bytes and input reads it reaches with every
hop (call, instruction, output, input, loads), and the successor each value of the byte sends the
guard to, `!` where a table read leaves its extent.

## Ledger

`tools/ledger.py PSID... [--json PATH] [--layout JSON] [--jobs N]` accounts for every byte of the
PSID image, per song state and in union over them, from one `walkback.walked` run and a trace of
init for each song; its report and printed line carry the [hardware outcome](#hardware-reads).
A byte takes the first class that holds:

| Class | Byte |
|---|---|
| `certified` | of an instruction the certificate runs |
| `forced` | of an instruction only forcing runs |
| `patched` | of an instruction only a kept patched run runs |
| `entry` | of an entry table slot, or an instruction only entry calls and play after them run ([entries](#entries)) |
| `state` | stored by the certified or kept patched runs |
| `target` | loaded by a load site of a transfer target (`targets` above) |
| `song` | loaded by those runs: song data |
| `init` | of an instruction init runs |
| `init_state` | stored by init |
| `init_data` | loaded by init |
| `fill` | in a run of one value, at least `FILL` bytes, of bytes none of the above holds |
| `untouched` | none of these |

A kept patched run counts for the song state its bases descend from; forced and entry runs give
instructions only, their accesses being no song's. Init runs once per song on the machine the
post-init states come from (`transliterate.c64_init`, which hands back its instruction starts
and access log); each run counts for the state it leaves. The image is what the PSID loads, so
no byte of it lies outside the load.

The `untouched` bytes of the union are what is left to explain, in two lists:

- `candidates`: unrun code. From each target of a direct transfer (either side of a branch, a
  `JMP` or `JSR` operand) of an instruction some run or init runs, the untouched bytes are
  decoded in a line to an exit or `JMP` (`stop`), or to a start of run code (`joins`), with no
  `BRK` or illegal opcode on the way. Each lists its bytes, the transfers into it and the
  instructions decoded. This is the only static decoding in the ledger: evidence of coverage
  the tools may have missed, never a class.
- `unexplained`: the maximal runs of the rest, each with a hex preview.

With a layout (`--layout`, or a gtpack layout JSON beside the PSID) the report adds, by span:
untouched runs inside its `code` range and each table, orderlist and pattern (`untouched`),
`init` and `init_data` bytes inside a table play reads (`init`), and `song` and `target` bytes
inside `code` outside every table (`play`); the last two are disagreements with the layout.

## Entries

A PSID names init and play; a player's other entries (stop, sound effect, volume, tempo) are
for a host program to call. The ledger finds them (`tools/entries.py`) from its first
classification and calls them before classifying again.

- **Finding**: from the image's load address, init, play and each untouched `JMP` to init or
  play, the `JMP abs` slots three bytes apart, both ways, while each slot's bytes and target
  lie in the image (`entries.vectors`). The slots no run touches are the entries, each with
  its target's kind: `init`, `play`, `code` (an instruction start of a run or of init),
  `decodes` (untouched bytes decoding to an exit or run code, as candidates do), `inside`
  (a byte inside a run instruction) or `data`. No other slot form occurs in the tunes here.
- **Running**: a slot to init or play is a vector: it is not called, and counts as `entry` in
  every song state. Every other slot is called from each song's post-init state and after
  `entries.AFTER` calls of play, with A, X and Y each from `entries.VALUES`
  (`0, 1, $7F, $80, $FF`, the parameters of a host API), under the run rule patched runs keep
  (`walkback.observe`: the call returns and its instructions keep to `forced.Code`, its I/O
  reads answered by `forced.Inputs`), the known starts growing with each kept call. From each distinct RAM a
  kept call leaves, play runs `entries.FOLLOW` calls under the same rule. Their edges are the
  state's `entry` evidence.

Entry runs are code-shape evidence, as forced runs are: real player code in made-up
circumstances, never part of a song's certified facts.

| `entries` key | Meaning |
|---|---|
| `slot`, `target`, `kind` | the slot, its `JMP` target and the target's kind |
| `calls` | calls kept (not for `init` or `play`) |
| `rejected` | `{reason: calls}` of the calls dropped, and of play's runs after them (`play after it: ...`) |
| `ran`, `after` | the instructions the kept calls, and play after them, run that no certified, forced or patched run does |
