# Scope of the run facts

Play's run facts (deity-informant-evidence's `runfacts.certify`) are held over a scope: the calls of play
they describe. `sidlifter/runscope.py` decides it for every tool that certifies, from what the
caller asks:

| Asked | Scope held | deity-informant-evidence |
|---|---|---|
| `--scope length` | each song's documented length in calls | `certify(..., calls=[N per state])`: those calls played, no claim past them; each record has `form` `played` and `scope` `{"calls": N}` |
| `--scope forever` | every call | `certify(...)`: a proof of all calls, or `Unproven` |
| `--scope length --limit SECONDS` | as a length, of at most that much machine time a song, and of just that much where none is documented | as a length |
| `--calls N` or `--calls N,N,...` | that count from each start state, or one per state in the facts' order | as a length |

Forever is the default scope (`runscope.DEFAULT`): with nothing asked, the facts hold over
every call, and a lift's proof covers play however long it runs. A length or a count of calls
is opt-in, through `--scope length` or `--calls`. The documented length of a song is its entry
in HVSC's `DOCUMENTS/Songlengths.md5`, keyed by the MD5 of the whole SID file, under
`--hvsc ROOT` (default `fixtures/`, where `make fixture` fetches the file), times the tune's
play calls a second, rounded up (`pysidtracker.songlength.song_calls`).

A length asked of a tune with a song the file does not list holds every call instead: one
line on stderr (`scope: forever, no documented length of state 1 under ROOT`), and the same
words as the scope's reason wherever it is recorded. A reduced tune, a variant or a generated
song has no entry: give `--calls`. Calls given win over `--scope`.

A lift from variants (`transliterate(..., variants=)`) takes each variant state's length from
the variant's own file. Tools that certify distinct images (`sidlifter/ledger.py`,
`sidlifter/proofsurvey.py`) hold an image several songs start from over the most calls of them.

## Where the scope shows

| Tool | Shows |
|---|---|
| `sidlifter/transliterate.py` | `scope ...` in its summary line, one a [player](players.md); `info["scope"]` |
| `sidlifter/stages.py` | a `scope ...` line; `scope` in `stamp.json` and `facts.json`, and each certificate record's `form`, `kind`, `calls` and `scope` |
| `sidlifter/why.py` | a `scope ...` line after `origin`; `scope` in `--json` |
| `sidlifter/stagediff.py` | `scope A -> B` where the two snapshots' scopes differ |
| `sidlifter/ask.py`, `sidlifter/reprocheck.py` | `; scope ...` ending the answer's line; a reproduction set's entry may hold `"scope"` and `"calls"` |
| `sidlifter/ledger.py`, `sidlifter/layout.py` | `scope` in the JSON and the printed line |
| `sidlifter/proofsurvey.py` | `scope` in the `certificate` stage; the summary counts tunes by scope |

A scope reads `MODE [CALLS... calls] (WHY)`: `length 5564 calls (Songlengths.md5 under
fixtures)`, `forever (default)`, `calls 300 300 calls (given)`.

## Cost of a tune's facts

    python3 -m sidlifter.playfacts SID... [--scope S] [--calls N] [--hvsc ROOT] [--json PATH]

One line per tune: the scope held, the seconds `transliterate.play_facts` took, the states,
the calls summed over them, the records' forms and the facts' instruction and access counts,
or `refused` with the reason (exit 1). `--json` writes each tune's record with every state's
`form`, `calls`, `scope` and `exact`.

## Stack images

`sidlifter/stackimage.sh EVIDENCE TAG` builds the image `TAG`: this repository's pinned
dependencies with the deity-informant-evidence checkout `EVIDENCE` built and installed over the pinned one
(`docker/stack.Dockerfile`). `IMAGE=TAG sidlifter/awstack.sh - CMD...` runs `CMD` in it
([reduce.md](reduce.md#questions)).

## Reads of voice 3

A play may read voice 3's oscillator and envelope, `$D41B` and `$D41C` (`runscope.INPUTS`). The
facts hold whatever each read answers, and a branch on one is followed both ways (deity-informant-evidence's
docs/facts.md, *Answers*); the C makes the read in its place. A tune is `Unproven` where an answer
decides an address or a transfer other than a branch, or leads to more states tha deity-informant-evidence's
limit. What is claimed is the same reads and SID writes in the same order where the reads give the
same bytes. It is not that they do on a C64: the C reaches a read at another cycle than the
original, and an oscillator or envelope read there may have moved on. `info["reads"]` holds the
claim and the reads the C does not make, and `sidlifter/sidtrace.py` checks it
([diagnostics.md](diagnostics.md)).

## RAM below the devices

A play that stores to `$01` can use the RAM at `$D000-$DFFF`, a shadow of the SID's registers
say, and the devices there too. deity-informant tells the two apart at each instruction by the
port (`deity_informant.underlay`, its docs/underlay.md); this repo gives it what is the C64's:
which values of the 6510 port map I/O in (`transliterate.C64`) and the port at play's start,
the driver's.

1. `transliterate.play_facts` asks deity-informant-evidence's banked orbit whether the calls of the scope use
   such RAM, each entered with the driver's port. With every call in scope it runs only where it
   is needed: the certified facts, followed along their transfers, do not show the devices
   mapped in at each use of their addresses, or they are refused and a first look at the calls
   finds such RAM.
2. Where they do, the facts are certified, and the synthetic ones found, for memory mapped by the
   port, and a play that stores to `$01` is entered through a stub that sets it
   (`transliterate.driven`). Any other play has the facts of flat memory.
3. `transliterate.under` passes the port to the lift. The C keeps the RAM at its own address, as
   any other, beside the device's `io_write`; an instruction that runs with I/O both in and out
   tests `$01`.

An instruction only synthetic paths reach, whose port nothing proves, traps where it uses a
device's address. `Unproven` still refuses, over every call, a mapped play that loads a device, and a scope of
every call whose banked orbit does not repeat; `deity_informant.underlay.Unmapped` names an
instruction that may reach such RAM at an address no fact bounds. A player that interrupts call
is refused before that, as its stores there are no SID writes of the machine, and takes the
interrupt route.

## Entry registers

The PSID driver enters play with the registers and flags its interrupt found in its idle loop,
which it restores after every call. `sidtrace.play_entry` plays a song's first calls on the
machine and refuses registers that vary. For the rest of the scope `sidlifter/entryproof.py` shows
from the certified facts that no call may change them: none reads or moves the stack pointer,
lets an interrupt in (flags are pulled only as play pushed them), pulls past its return address, takes the stack page by address, or stores
to the driver, its vectors, or what times its interrupts, and init leaves no NMI enabled. Then
each call is followed by one entered alike. Where the facts do not show it, every call of the
scope is played on the machine.

## Repeated play calls

sidlifter enables Deity Informant's iterator mode for tune lifts and
table analysis. Init establishes the starting state for each song. Each play
call carries its memory changes into the next call. This applies to a declared
play routine and to a player recovered from an interrupt handler. The call
scope still determines how far the evidence holds.

The Python API uses `cgen.Translation(iterator=True)` or
`cgen.lift(..., iterator=True)`. To select the same model with
`python -m deity_informant.cgen`, pass `--playroutine-iterator`. Deity Informant leaves
the option off by default.

## Interrupt-driven SIDs

A tune is interrupt-driven where the PSID driver does not call a play of it again and again
(`sidtrace.played`): its header has no play address, the start song's init takes the driver's
interrupt over, or its play never returns.

Where jennings-handler's `player.find` gives every song a player at one entry
(`sidlifter/interrupt_play.py`), the lift is that player's, as a declared play routine's: from the
RAM of its first call, over the documented length in calls at the player's own period, or over
`--calls` calls of it. The player has to make the machine's SID writes in every call of the
scope, and `sidlifter/sidtrace.py` judges the build by those writes. Songs are taken one at a time,
the start song first, each compared over its whole scope before the next is run, so the first
one refused ends the search. Any other tune takes the interrupt route below, as does one whose player the certifier refuses for loading a device, or
whose lift has an unbounded access or an overrun rule that changes its writes. The lift of a player found this
way holds the branches its songs run over the scope, with no synthetic facts for the others.

Use a non-BASIC RSID or a PSID with a zero play address. For example, to
translate Soundmonitor's foreground sample loop and raster handler together,
set `HVSC_ROOT` to the local `C64Music` directory and run

```sh
python -m sidlifter.transliterate "$HVSC_ROOT/DEMOS/0-9/3_Oversample.sid" \
    out/oversample --header player.h --verify-interrupts
```

The command searches the tune's ancestors for `DOCUMENTS/Songlengths.md5`.
Supply `--hvsc ROOT` for a separate collection or `--calls N` for unlisted
material. A comma-separated list sets a separate count for each song.
The interrupt route defaults to the documented duration, counted in calls
at the pace the machine is measured to play the song at, and requires a
finite scope. The manifest `interrupts.json` records the scope and cycle
endpoints indexed by one-based song number.

sidlifter uses jennings-handler to collect observed instruction
sites under the SID driver, each song run once and the songs side by side. It emits C from deity-informant-6502 instruction
templates for those sites. The program reads live operands and shares
registers, the hardware stack and banked memory between handlers and
foreground code. Execution outside the translated instruction set stops
with a diagnostic. The hardware model supplies instruction timing,
interrupt entry, bus stalls and device behavior.

This output targets the vagrant-moses native host ABI. It uses the original
SID file for its initial memory and does not produce a standalone C64 PRG.
`--verify-interrupts` compiles the generated C with `CC` (default `cc`).
A second machine runs that shared object while the reference runs the
original CPU. The comparison covers every SID write including repeated
values, cycle, writing PC and last data load, plus device events and
canonical machine state at checkpoints through the final cycle.
Use a trusted compiler and output directory.
