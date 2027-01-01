# Residue census

Every construct of a generated translation either translates an original instruction or is
**residue**: a place where the lift kept the 6502's machine model instead of the program's
meaning. `sidlifter/residue.py` lists each residue **site** `(kind, address, detail)` of a
translation, and apart from them the traps that guard invalid input (kind
`invalid-input-guard`, informational). Detection reads the C's clang AST, the generated header and the original PSID
(jennings coverage of init, sidtrace's C64 for the memory init leaves); cgen's `info`
attributes a site to the original's addresses and classifies each trap (`trap_info`). The census
reads a translation as one file (its single-text form), so its sites do not depend on how the
build splits it into translation units.

    python3 -m sidlifter.residue ghouls fuzz-rti-0 path/to/tune.sid [--kind code-as-data ...] [--json]
    python3 -m sidlifter.residue ghouls --cells
    python3 -m sidlifter.residue ghouls --storage
    python3 -m sidlifter.residue --write-manifest

A target is a tune, a fuzz player `fuzz-<style>-<seed>` (`sidlifter/fuzzplayer.py`) or a PSID path.
`--cells` lists each promoted variable on an instruction byte with its role and the kind that
counts it. Code-size constructs (K1-K6) are no machine model and are reported by
`sidlifter/costs.py` ([costs.md](costs.md)), not here.

## Kinds

Tune code is every function of the `.c` with an entry in `info["provenance"]["functions"]`,
and `cgen_init` (the PSID's init address); cgen's runtime (`rd`, `wr`, `rdCj`, `B<b>c<j>`,
`cgen_out<j>`, `oob_*`, `codechk`, `cgen_var`, ...) is not. A site's address is exact where the kind's definition
gives one; otherwise it is the original entry of the tune function holding the construct,
and the detail names the construct by its C text.

An access's **interval** is the hull of the addresses its C expression can take, each variable
over its C type: a subscript of a header array (`R*`, `C*`, a region slice, `CGEN_IX`) its base's
origin plus the index's interval, within the held array (else the block) holding the base;
`rdCj(p, y)` the interval of `p + y` within span `Cj`; `rd`/`wr`/`oob_rd`/`oob_wr` that of
their address.

Standalone lifts derive the held arrays from `info["memory"]`. As in the
`CGEN_ARRAYS` inventory, scalar state, instance fields and separately
addressed block objects have their own records. A packed lane maps each
physical element through `strides` or `indices`. A state field additionally
requires all its accesses to select elements by constant, instance
projection or aligned induction. Immutable objects in `windows` have
per-state origins and bounds. The compiler zero-fills any unreachable
`padding` in the backing bytes. Tracker views share the underlying
storage and report their machine addresses in `info["layout"]["views"]`.

Use `--storage` for a separate check of all arrays including the packed
state fields and per-state objects. It reports instruction overlaps even
where an initialized object replaces the bytes executed by init. The
diagnostic does not update the manifest. `Census.logical_gaps()` also
reports gaps in the original address space, including bytes eliminated by
packing.

A **block** `B<b>` (`info["blocks"]`, `B<b>_ORG`, `B<b>_LEN`, stored by `CGEN_STORAGE`) holds
the image's bytes; the held arrays and regions are **slices** of it (`#define C1 (B0 + (C1_ORG -
B0_ORG))`, `R<k>` likewise), each named by its macro as the C spells it. A block's
**padding** (`padding`, inclusive runs) is zero bytes no slice holds; it is no code-as-data or unwritten-held byte.
A read of the block itself is past a machine check: `B<b>[(uint16_t)(p - B<b>_ORG)]` in the arm
of an `if` testing `cgen_out<j>(p, k)`, or the checked block read `B<b>c<j>(p, y, k)`. Either
reaches only the runs of object `j` (`CGEN_OBJ<j>_LO` and `_LIM`, or `_ORG` and `_LIM`: each
run from `lo` to `lo + lim`); a block read with no such check reaches its interval. A block
read is no address-dispatch site; its check's trap is classified as any other
(invalid-input-guard for `objchk`).

A **cell** is a promoted variable (`info["state"]["vars"]`) on a byte of one of the lift's
instructions (`info["starts"]`, lengths from the memory init leaves). Its role is the byte's
in the instruction: the opcode, an immediate, a **transfer** operand (a branch offset, a `JMP`
or `JSR` operand) or an **address** operand (any other mode). It is **reached by address**
when `cgen_var` finds it (a case of its switch). A cell's own value is program state; it is
residue only through the role below. An address operand cell is a pointer variable, the
program's meaning: the accesses through it count where they are printed as residue.

| Kind | Site | Address | Detail |
|---|---|---|---|
| `code-as-data`: code held as data | the held array bytes that are instruction bytes: of the lift's instructions or of those jennings sees init execute for any song; one site per array and set of accesses whose interval meets a run of them | the first byte | array, runs, bytes, the accesses |
| `unwritten-held`: unwritten memory held | the held array bytes outside the loaded image and the I/O page that init writes for no song and no store's interval meets; one site per array and set of accesses | the first byte | array, runs, bytes, the accesses |
| `hull-gap`: hull gaps | held bytes between the first and last certified addresses that a table access skips | instruction PC | direction, array, inclusive runs and byte count |
| `replayed-init`: replayed init | a non-empty `CGEN_IO`, `CGEN_LIT` or `CGEN_CP` table: init's effect replayed, not translated | init's entry | entry count |
| `address-dispatch`: address dispatch | a call of `rd`, `wr`, `rdCj`, `oob_rd`, `oob_wr`, `codechk` or `cgen_rd`; a subscript by a machine address; a cell reached by address of an instruction with no transfer operand cell | function entry, or each instruction whose address operand cells the call's address reads; the cell | the call or subscript; `cell reached by address` |
| `address-value`: machine addresses as values | a literal spelled `CODE_ORG` or `IMG_ORG`: one site per switch whose condition or case labels hold one, else per (function, use, address) of the `+`/`-` expression around it; each instruction with a transfer operand cell and no such switch | a switch: the printed switch (`info["provenance"]["switches"]`) whose computed jump's targets (`info["jumps"]`) hold the cases with the fewest others, if one; else function entry; the instruction | `switch over n code addresses`, `compared`/`stored`/`argument`/`value` and the address, or `transfer operand of $pc: cells` |
| `flags-value`: status register as a value | a maximal `\|` expression one of whose operands is the constant `0x30` and another a `<<` | function entry | the expression |
| `deopt`: translatable deopt | a trap of `info["traps"]` whose `trap_info` is neither implied-guard nor invalid-input-guard, or untabled | the trap's pc; function entry if untabled | `trap(k)` and its kind |
| `implied-guard`: redundant guard | a trap whose `trap_info` has `implied_by` set to more than the entry guard or is `proven` | the trap's pc | `trap(k)`, kind, what implies it |
| `goto`: unstructured control | a goto edge of `info["provenance"]["gotos"]` that is no edge of the tune's construct map (`tunes/<tune>/constructs.json` `goto` entries from lifted code; any goto for a PSID or fuzz player) | the edge's source | `goto` target |
| `stray-function`: unstructured control | a function of no procedure nor shared tail of the original (below) | the function's entry | function |
| `constant-voice`: unstructured control | an `io_write` at a constant SID address belonging to a proven voice family at that PC | instruction PC | register |
| `extra-decisions`: lift complexity | a condition testing an opcode cell that is no flag, plus each function's control decisions beyond its original branches | the cell or function entry | the cell or `n decision points, m original branches` |
| `value-select` (informational) | a function containing a conditional expression with two constant integer arms | function entry | number of condition atoms selecting constants and total decision points |
| `duplicate-code`: duplicate emission | each printed copy of an original instruction past its first (`info["emission"]["copies"]`: a tail the structuring prints in place, a callee inlined at several sites, an instruction several lift nodes hold); separate instructions of the original are no copies | the instruction | `copy i of n` |
| `duplicate-check`: redundant check | each trap path past one per check (`cost.sites` over `info["emission"]`) | the check's instruction | the trap and which path |
| `invalid-input-guard`: guard on invalid input (informational) | a trap every guard of which traps input the original's meaning does not define, or that only the entry guard implies (below) | the trap's pc (for a check hoisted to a pointer's definition, the store completing the pointer, `Program.slack`) | `trap(k)` and its kind |

The hull census uses single-PC `table-read` and `table-write` constructs
with certified access sets. A surviving `tables:i` location must name one
use of that instruction in that direction. The compiler's `table_accesses`
record supplies the direction and copy PCs. Fused or copied origins,
multiple bank mappings and multiple bus slots do not uniquely identify
the emitted access. Slot zero must account for the whole address set.
The census intersects the gaps with the named
region and held arrays, excluding block padding. A site lacking exact
attribution contributes no gaps. Static bounds and synthetic witnesses
cannot establish which bytes a certified song access skips. Other sites
can use those same bytes, so a gap alone gives no licence to delete data.

For `constant-voice`, Jennings Handler groups stores using the certified
play facts and post-init image retained by the lift. The census joins each
`io-write` to its C call by line and column, and requires a matching
instruction PC and SID bus address in a voice family. A mirrored write must
match its emitted mirror address. Computed addresses,
init replay, ambiguous PCs and bank-dependent mappings are excluded.
This applies to arbitrary PSIDs and generated players as well as named tunes.

A **subscript by a machine address** is a subscript of held array `X` (a slice's macro
resolved; a block or region slice is none) whose index (with the offset of a pointer base `X +
o`) is a sum with a non-constant term and the term `- X_ORG`: the C forms the 16-bit machine
address and converts it to an offset of `X` (`C1[v7 + v6 - C1_ORG]`, `CGEN_IX(C1, p - C1_ORG,
y)`), where an object offset (`R0[0x22 + v5]`) is none. A dispatcher call whose address reads
an address operand cell (`rdC2(V1_f3D[v1] << 8 | V1_f3C[v1], y)`) translates that cell's
instruction and is counted there, at its pc and per copy.

A function is a **procedure** of the original when its entry is init, play, the stub that enters
play as the PSID driver does (`info["entry"]`) or the target of a
`JSR` of the lift's instructions (its operand in the loaded image or as init leaves it, or each
target `info["jumps"]` gives for a `JSR` whose operand the program writes), or when it is an
instance function (`index`: the copies of an unrolled body, [constructs.md](constructs.md)'s
*Rule*). A function entered at a `JSR` whose operand the program writes is the procedure that
dispatches over its targets when every `JSR` reaching it (`calls`) has the same target set
(`info["jumps"]`). A function whose `pcs` hold an `RTS` and that code outside it enters by a `JMP`, a
computed `JMP`'s arm (`info["jumps"]`), a branch or falling through, with no `JSR` targeting
it, is a shared tail of the original: its procedures end in it, and the C returns where its
`RTS` does, whatever the C's own calls of it look like (a caller the C inlines leaves its call
of the tail before more of the inliner's work). Any other function (one no code outside it
enters, or that returns by no `RTS` of its own) cuts the original's procedure where it has no
boundary.

An opcode cell is a **flag** when `info` bounds the values the program writes to it: its
entry in `state.opcodes` has a finite value set (`values`, which the C tests and assigns by
the names in `enum`), or, failing one, an `opcode` guard of `trap_info` checks it (`addr`),
its `ok` the values the C takes as the program's own and a trap (deopt) the rest. Testing a
flag is the original's decision, an atom and an original branch of its function. An opcode
cell of unknown values is a site: the C would interpret opcodes.

extra-decisions' atoms are the leaves of `&&`, `\|\|` and `!` (through casts and a comma's value) of each
`if`, `while`, `do`, `for` and `?:` condition, non-constant, and one per `switch`; a test with
an arm that starts with `trap` has none (its trap lists it), the statement after an `if` without
`else` whose arm ends in `continue`, `break`, `return` or `goto` counting as its other arm,
nor one with an arm that is a
dispatcher call (address-dispatch lists the call). A function's original branches are the conditional
branches and computed jumps (`info["jumps"]`) among its `pcs`; each atom stands for at least
one of them (a folded function's atom for each copy's or a shared one), so a function with
more atoms than branches has at least the difference of its own.

A `?:` with two constant integer arms contributes to the total decision count
as a value selection. The control count excludes those atoms. For example,
`carry ? 6u : 0u` computes the same adjustment as `carry * 6u` for a boolean
carry. A conditional guarding a load, call or other nonconstant arm contributes
to control. The opcode-cell and dispatcher rules still apply.

cgen's traps take only `k`: no C restores machine state, so every address-value and flags-value construct
counts.

duplicate-code and duplicate-check read deity-informant's `info["emission"]` (its cgen.md, *Translation cost*), whose
ideal the program sets: each original instruction printed once, and one check per pointer
definition (the instructions last writing a pointer's bytes, or an index register over a run
of data, on a path to the access, from the code alone) that some access needs checked,
covering every access through it (`p + y`, `y` a byte). Every check counts: the memory map's
(`objchk`, `cgen_outj`), `rdCj`, `codechk`, a bounded access's test and the register guards
of `index` traps.

### Traps

Each trap `k` of the C is one site (however many `trap(k)` calls print), classified by
`info["trap_info"][k]` in this order:

1. **invalid-input-guard** when its `implied_by` is `["entry"]`: only the declared song range makes the guard
   redundant. The C does not depend on the song count, so the guard traps invalid input and
   stays; the census prints it as implied by the entry guard.
2. **implied-guard** when its `implied_by` is otherwise set (other traps or constants already keep every
   guard's register inside what it lets pass) or it is `proven` (the lift's values at every
   guard lie inside): the guard should not exist.
3. **invalid-input-guard** when every guard traps input the original's meaning does not define:
   - `entry`: an entry register outside its declared values (init's `A` outside the songs);
   - `index` whose every table's extent ends the data (`by` `loaded`, `object`, `code` or
     `column`): past it the original reads or writes beyond its data (the loaded program, the
     next object, code, a byte another column reads);
   - `objchk`, `window`: a pointer outside the object it points into, or into a zone's window
     (an `objchk` of the machine model's rule, `def` `machine`, among them);
   - `jam`: the translation of `JAM`, which stops the machine.
4. **deopt** otherwise: `opcode`, `codechk`, `path`, `ind`, `transfer`, `return`, `txs`,
   `decimal`, `sp`, `bank`, `stack`, `zone`, `entry_sp`, `port`, an `index` whose table ends at
   a `target` or `wrap`s, a `mixed` trap with any guard of these, or a trap without
   `trap_info`: a deopt the lift could translate.

## Manifest

`tests/residue_manifest.json` holds every tune's and fuzz player's residue sites by kind
(`sites`), its invalid-input guards and value selections (`informational`, outside the residue total), a cause per group and
kind (`causes`: the tune, or `fuzz-<style>` over its seeds) and the pins it was made on.
`tests/test_residue.py` requires each target's detected sites to equal its manifest entries:
a new site fails as a regression, a removed one until the manifest records the improvement.
`--write-manifest` rewrites the sites for the installed pins, keeps the cause of each (group,
kind) still present, and lists the new ones to write; a pin bump's change to the lift is then
the manifest's diff.

Informational by construction: the `jam` motif's JAM trap. The `rmw` motif's ISC immediate
and the `smc` style's operand cells are immediates: state, no site. The manifest's causes name
the rest, which are lift residue.

### Cross-check against the previous backend

`tests/legacy_residue.json` preserves the original census.
`test_migration_residue_limits` requires the same targets and checks the
total number of sites of each kind against that file. It also compares
the bytes reported by hull-gap and code-as-data sites. Repeated gaps
at different PCs contribute separately. The ordinary manifest test
continues to require an exact match of every site.

Some site lists change even when physical data shrinks. In Automatas,
the reads at $13F4, $1406, $1410, $1420, $1426 and $143F select
different subsets of shared data. Every skipped byte at those sites
was held by the previous backend. In Emomyst, $1946 and $1953 remain
in a shared allocation as two separate code overlaps inside the
former $1939 through $1953 span. In Incoherent, $0C49 contributes
one site for the extra copy. Its two source locations are the
inlined switch and the caller's return in the default arm.

## Undercounted and accepted constructs

- A data address stored as a pointer's seed (`R0[0] = (uint8_t)(R4_ORG)`, `S_C9 =
  (uint8_t)(R63_ORG + 0xAB)`) is no site of its own: the pointer counts where it is used (a
  subscript by a machine address, a dispatcher call). Only
  `CODE_ORG`/`IMG_ORG` literals are address-value. A dispatcher call with `Rk_ORG + c` in its address
  (`rdC0(R3_ORG + 0x52B, v)`) is one address-dispatch site as a call.
- A computed device register address (`io_write(0xD402 + v, ...)`, a register of a voice
  indexed by the voice) is accepted: the 6502 writes the SID through indexed addressing and
  the C keeps one I/O write per original store.
- A redundant guard trap_info does not find implied is invalid-input-guard.

## Attribution `info` lacks

- Each printed operation's original instruction (a C source range to pc map): address-dispatch (other
  than calls through address operand cells, and cells reached by address), address-value (other than switches and transfer operand cells),
  flags-value and extra-decisions sites name their function's entry. A function
  whose instructions all lie in another's (`pcs`) is inlined there; the other's address-dispatch and
  flags-value sites equal to its own up to the names of locals (`v<n>`) are its copies, counted once.
  Equal calls within one function may be one instruction duplicated or several; each counts.
- Accesses without an exact PC and slot, including indirect reads with multiple
  address sources. The code-as-data and unwritten-held checks retain their
  type-bounded intervals for all accesses.
- Each folded copy's instructions (`copy_pcs`): extra-decisions compares a folded function's atoms with
  all its copies' branches.
- Which instruction consumes a pushed status byte (a push to pull pairing of the stack, and
  each flags-value expression's `PHP`, `BRK` or interrupt): flags-value counts every composed status byte,
  a `PLP`/`RTI` round trip and one the program reads as data alike.
