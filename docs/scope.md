# Scope of the run facts

Play's run facts (awhbitahl's `runfacts.certify`) are held over a scope: the calls of play
they describe. `tools/runscope.py` decides it for every tool that certifies, from what the
caller asks:

| Asked | Scope held | awhbitahl |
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
the variant's own file. Tools that certify distinct images (`tools/ledger.py`,
`tools/proofsurvey.py`) hold an image several songs start from over the most calls of them.

## Where the scope shows

| Tool | Shows |
|---|---|
| `tools/transliterate.py` | `scope ...` in its summary line, one a [player](players.md); `info["scope"]` |
| `tools/stages.py` | a `scope ...` line; `scope` in `stamp.json` and `facts.json`, and each certificate record's `form`, `kind`, `calls` and `scope` |
| `tools/why.py` | a `scope ...` line after `origin`; `scope` in `--json` |
| `tools/stagediff.py` | `scope A -> B` where the two snapshots' scopes differ |
| `tools/ask.py`, `tools/reprocheck.py` | `; scope ...` ending the answer's line; a reproduction set's entry may hold `"scope"` and `"calls"` |
| `tools/ledger.py`, `tools/layout.py` | `scope` in the JSON and the printed line |
| `tools/proofsurvey.py` | `scope` in the `certificate` stage; the summary counts tunes by scope |

A scope reads `MODE [CALLS... calls] (WHY)`: `length 5564 calls (Songlengths.md5 under
fixtures)`, `forever (default)`, `calls 300 300 calls (given)`.

## Cost of a tune's facts

    python3 tools/playfacts.py SID... [--scope S] [--calls N] [--hvsc ROOT] [--json PATH]

One line per tune: the scope held, the seconds `transliterate.play_facts` took, the states,
the calls summed over them, the records' forms and the facts' instruction and access counts,
or `refused` with the reason (exit 1). `--json` writes each tune's record with every state's
`form`, `calls`, `scope` and `exact`.

## Stack images

`tools/stackimage.sh AWHBITAHL TAG` builds the image `TAG`: this repository's pinned
dependencies with the awhbitahl checkout `AWHBITAHL` built and installed over the pinned one
(`docker/stack.Dockerfile`). `IMAGE=TAG tools/awstack.sh - CMD...` runs `CMD` in it
([reduce.md](reduce.md#questions)).

## RAM below the devices

A play that stores to `$01` can use the RAM at `$D000-$DFFF`, a shadow of the SID's registers
say, and the devices there too. A lift tells the two apart by the address alone, so
`transliterate.separated` gives that RAM addresses of its own before anything is certified
(`tools/underlay.py`), and the facts, the tables and the C see one flat program:

1. awhbitahl's banked orbit (`awhbitahl.banked`) over the scope records what the port maps at
   each access of each instruction, each call entered with the port the driver sets. With every
   call in scope it runs only where it is needed: the certified facts, followed along their
   transfers (`underlay.keeps_io`), do not show the devices mapped in at each use of their
   addresses, or they are refused and a first look at the calls finds such RAM.
2. An instruction that reaches a device's address only with I/O out moves, with every
   instruction sharing its memory: the high byte of its operand and the bytes in each start
   state go to free pages, `info["underlay"]` (`pcs`, `from`, `to`). One that always runs with
   I/O in stays a device access.
3. The moved program is run again and may show no such access.

An address a counted scope reaches only with I/O out is memory where it is, and nothing moves
(`transliterate.device_spans`).

`Unproven` names the instruction where no operand separates the two: one that runs with I/O
both in and out (a C access is of one kind), a pointer or a store by the address's high byte,
an operand play reads or stores to, RAM that is code. So are a scope of every call whose banked
orbit does not repeat, no free memory, and an overrun of a table that moved. A player that
interrupts call is refused before that, as its stores there are no SID writes of the machine, and
takes the interrupt route.

The port is followed from the runs into the synthetic paths: an instruction there that uses a
device's address without I/O shown to be in is left out, and a path to it traps.

## Interrupt-driven SIDs

A tune is interrupt-driven where the PSID driver does not call a play of it again and again
(`sidtrace.played`): its header has no play address, the start song's init takes the driver's
interrupt over, or its play never returns.

Where jennings-handler's `player.find` gives every song a player at one entry
(`tools/interrupt_play.py`), the lift is that player's, as a declared play routine's: from the
RAM of its first call, over the documented length in calls at the player's own period, or over
`--calls` calls of it. The player has to make the machine's SID writes in every call of the
scope, and `tools/sidtrace.py` judges the build by those writes. Songs are taken one at a time,
the start song first, each compared over its whole scope before the next is run, so the first
one refused ends the search. Any other tune takes the interrupt route below, as does one whose player the certifier refuses for loading a device, or
whose lift has an unbounded access or an overrun rule that changes its writes. The lift of a player found this
way holds the branches its songs run over the scope, with no synthetic facts for the others.

Use a non-BASIC RSID or a PSID with a zero play address. For example, to
translate Soundmonitor's foreground sample loop and raster handler together,
set `HVSC_ROOT` to the local `C64Music` directory and run

```sh
python tools/transliterate.py "$HVSC_ROOT/DEMOS/0-9/3_Oversample.sid" \
    out/oversample --header player.h --verify-interrupts
```

The command searches the tune's ancestors for `DOCUMENTS/Songlengths.md5`.
Supply `--hvsc ROOT` for a separate collection or `--calls N` for unlisted
material. A comma-separated list sets a separate count for each song.
The interrupt route defaults to the documented duration, counted in calls
at the pace the machine is measured to play the song at, and requires a
finite scope. The manifest `interrupts.json` records the scope and cycle
endpoints indexed by one-based song number.

Gravity Inversion uses jennings-handler to collect observed instruction
sites under the SID driver, each song run once and the songs side by side. It emits C from cloudchaymber instruction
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
