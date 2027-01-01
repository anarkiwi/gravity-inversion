# Data footprint

A hand translation holds exactly the original's data: `sidlifter/footprint.py` checks it per byte
against jennings coverage of the original. Each tune's generator (`tunes/<tune>/gen_*.py`) maps
the hand C back to original addresses:

| Map | Content |
|---|---|
| `held(psid)` | `{array: original addresses}`: each C array holding original bytes, element *i* at the *i*-th address (also the map of the hand C's reads in `tests/test_eventlog.py`) |
| `named(psid)` | `{what the C has instead: original addresses}`: bytes the original reads as data that the C keeps as variables or translates into code (a switch for a jump table, a voice index for a patch table) |

Coverage runs init and play over a list of runs (PSID, play calls per song, songs):

| Set | Bytes |
|---|---|
| used | read or written as data (`READ`, `WRITE`), I/O and the stack excluded |
| footprint | used bytes, and the image's non-instruction bytes (jennings' listing of the runs) |
| operand state | instruction bytes the original writes |

`check(original, held, named)` returns the runs of each, all empty for a clean translation:

| Result | Bytes |
|---|---|
| extra | held bytes outside the footprint: instruction bytes the original does not read as data, RAM it never writes |
| missing | bytes read as data, outside zero page and operand state, neither held nor named |
| overlap | held bytes also named |

Each tune's `test_data_footprint` checks its hand C over the runs of its tests (songs to their
lengths, patched variants). The CLI checks every song for the construct map's frames:

    python3 -m sidlifter.footprint commando incoherent automatas ghouls emomyst

Where the original's behaviour depends on addresses (absolute pointers in its data, reads past a
table's end), the hand C resolves an original address to the array holding it. An access to an
address it does not hold traps: `trap(k)` in `sidlifter/c64/driver.c` (the generated C's, `cgen_trap`
set to the site's code `k`, then a JAM), which `sidlifter/sidtrace.py` reports. The generated C
traps only on guards other than the memory map's: an access the map bounds reads 0 outside
its object, and a store there writes nothing (deity-informant's `overrun="zero"`). Each tune's
`test_outside_data_traps` drives its traps from patched data.

## Reusing reference coverage

CI stores the emulator's coverage maps in `GI_FOOTPRINT_CACHE`. Each map covers
one exact PSID byte sequence, ordered song selection and play count per song,
with separate entries for playback alone and playback including init. Every
footprint run rebuilds the instruction mask and checks the current translation
against the map. CI separates caches by suite, Python version, installed
packages and `sidlifter/playmap.py`.

For local comparisons, use a fresh directory for each emulator environment.
Run the same command twice to compare cold and warm runs. Unset the variable
to force replay.

    GI_FOOTPRINT_CACHE="$PWD/out/footprints" python -m pytest -q tunes/automatas/tests/test_automatas.py::test_data_footprint
