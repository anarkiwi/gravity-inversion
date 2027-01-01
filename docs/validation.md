# Layout validation tools

External references for validating recovered memory layouts: player identity (SIDId), address
bytes found by tracing (sidreloc), and layouts known from source (GoatTracker 2's player).

## Image

`docker/vtools.Dockerfile` builds `gi-vtools` with one cached stage per tool; every source is
fetched at build time and verified (git commit, sha256), never committed:

| Tool | Source | Pin |
| --- | --- | --- |
| `sidreloc` | Linus Akesson's sidreloc 1.0, linusakesson.net/software/sidreloc | `SIDRELOC_SHA256` |
| `gt2reloc`, `examples/*.sng` | GoatTracker 2.77, sourceforge.net/projects/goattracker2 | `GT2_SHA256` |

```bash
python -m sidlifter.vtools build     # docker build -f docker/vtools.Dockerfile -t gi-vtools docker/vtools
python -m sidlifter.vtools check     # exit 0 when the image exists
```

Containers run as the calling user. Bind mounts must come from a path the Docker socket proxy
allows (`/scratch`); the tools mount the inputs' common parent read-only and write into `out/`
(gitignored) of the worktree.

## SIDId

`pysidid -m PATH... [--json OUT] [--cfg CFG] [--jobs J]` prints
`path<TAB>player` for each match. Use the JSON file for layout scoring.
It maps resolved paths to lists of player names in signature order and
keeps unidentified files as empty lists. The scanner and bundled
`sidid.cfg` come from `pysidtracker.sidid`. Versioned sub-signatures keep
their configured names such as `(JCH_NewPlayer_V17)`. Tunes of one
player should yield one layout modulo relocation.

## sidreloc

`python -m sidlifter.sidreloc TUNE.sid... [--pages N] [--zp LO-HI] [--frames F] [--out DIR]`
relocates each PSID by `N` whole pages (default 1; zero page kept unless `--zp`) and writes
`DIR/<name>.reloc.json` (default `out/sidreloc`):

| Field | Meaning |
| --- | --- |
| `load`, `size`, `pages` | the tune's load address and length, the page offset |
| `roles` | addresses by sidreloc's program map: `hi` (address high byte, `R`), `zp` (zero-page address, `Z`), `static` (`=`), `undetermined` (`?`), `unused` (`.`) |
| `zp` | `{old: new}` zero-page addresses |
| `changed` | `{address: [old, new]}` bytes that differ in the relocated image |
| `disagree` | addresses where `changed` and `roles` disagree (a `hi` byte not moved by the offset, a `zp` byte not moved as `zp` says, any other change) |
| `error`, `warnings` | the exit status (`ok`, `no solution`, `verification failed`, ...) and its warning bits |

Whole-page relocation changes only high bytes; sidreloc does not report which low byte pairs with
a high byte.

## Ground truth from source

`python -m sidlifter.gtruth [SNG...] [--variant NAME=OPTS] [--out DIR]` packs each song (default
GoatTracker's bundled examples) with `gt2reloc` per variant (default `base`, and `w2000`: player
at `$2000`, zero page at `$80`). `gt2reloc` is patched (`docker/vtools/gt2-listing.patch`) to
write its assembler's input (`GT2_SOURCE`) and a JSON listing (`GT2_LISTING`): one line per
assembled atom (`off` from the load address, `type`, `op` and `arg` or `exprs`/`res`, `len`) with
expressions as trees (`["%", "mt_patt3", 256]`), then one line per symbol (`sym`, `value`,
`label`: defined as a label rather than by `=`). `DIR/<variant>/` (default `out/gtruth`) holds
`<song>.sid`, `.s`, `.jsonl` and `<song>.truth.json`:

| Field | Meaning |
| --- | --- |
| `load`, `size`, `sid` | load address, image length, the `.sid` file |
| `symbols` | `{name: {value, label}}` |
| `regions` | data regions (below), in address order, then `parallel` groups |
| `refs` | address references: code operands (`in` `code`; `mode` from the opcode, `mn`) and data elements (`in` `data`), each with `at`, `size`, `role` (`addr`, `lo`, `hi`), `target`, `sym` (the label it names, else an equate) and `offset` (`target` minus `sym`) |
| `mismatches` | addresses where the listing's bytes differ from the image (empty) |

Regions are the runs of data atoms split at label addresses; unlabelled bytes continue the
region before them, and a run that starts unlabelled is a region without labels:

| Kind | Declaration | Fields |
| --- | --- | --- |
| `bytes`, `words` | constant `.BYTE` / `.WORD` (or `.RES`) | `count` |
| `pointers` | `.WORD label`, or `X % 256, X / 256` pairs | `targets` |
| `addr_table` | a `X % 256` table and a `X / 256` table of equal targets | `hi`, `hi_labels`, `targets` |
| `addr_lo`, `addr_hi` | an unpaired half (a jump table of low bytes) | `targets` |
| `records` | one-byte labels `f1..fk` at consecutive addresses, then rows of `k` values | `stride`, `count`, `fields` (`labels`, `offset`) |
| `parallel` | adjacent `bytes` regions of one length (more than one element, none a pointer target) | `labels`, `addrs`, `count` |

Every region has `kind`, `labels`, `addr`, `size`, `count`; a region some table or pointer
points at has `target_of` (the pointing regions' addresses). Code indexes arrays from bases that
need not be their labels (`lda mt_insad-1,y`): those are the `refs` with a nonzero `offset`.

## Table oracle of the curated tunes

`tunes/<tune>/tables.json` holds the tune's true tables in the region schema above, the
player's own (frequency and jump tables, per-voice variables, gosub stacks) as well as the
song's. `python -m sidlifter.tabletruth build TUNE... [--out DIR]` rebuilds it from the tune's
source (`SOURCES`; the readers other than ACME's are in `sidlifter/tablesources.py`):

| Tune | Source |
| --- | --- |
| commando | the ACME source and the label file of its rebuild |
| automatas | pydefmon: `spec.build_facts` for the tables, `Tune.from_replay` for the packed song's rows, patterns and arranger walk, `NOTE_PITCH_LO/HI` for the note count |
| incoherent | pygoattracker: `decompile_sid().info.layout` for the song data, `gt2spec` labels for the player's |
| emomyst | pysidwizard: its .sid reader's SWP layout, its playspec binder stages, and the SID-Wizard 1.7 player.asm access idioms and sizes |
| ghouls | FXDRIVER version 6 and the shipped driver's differences (21 commands, 3-deep gosub stacks in RAM), declared in `tablesources.py` and checked against the image |

Fields beyond the region schema:

| Field | Meaning |
| --- | --- |
| `source` | what gives the region |
| `size_from` | what gives its length, where the source gives only a base |
| `role: state` | variables play writes; their bytes are not compared with the image |
| `views` | other labelled bases into a table, each with its own `addr`, `size` and `count` (commando's are names) |
| kind `stream` | data play reads through a zero-page pointer, with `target_of` |
| `blocks` | (top level) a block play clears or copies across several tables |

`mismatches` lists the addresses where the truth and the PSID image disagree: a table byte
the library reads otherwise than the image holds, a value the library refutes (defMON pitches
against `NOTE_PITCH_LO/HI`, GoatTracker jump entries against their handlers, SID-Wizard chord
pointers against the chords' starts), or a failed ghouls check (a jump target that does not
decode as code, jump-table halves that do not tile the bytes up to NOTES_LO, a GOSUB or RETURN
handler without its stack accesses, a missing dispatch or pointer-load idiom, a note off the equal-tempered C0..C8 scale on the NTSC clock, an effect
list naming no voice).

emomyst's ADSR_EXPTB is one table with EXPTABH, FREQTBH and the slope bytes up to FREQTBL
(player.asm: ADSR_EXPTB "must be right before EXPTABH", and its index adds up to 24), with
views EXPTABH and FREQTBH.

`sidlifter/playerlayout.py` resolves
the format through pysidtracker's registry and identifies variables, tables and
pointer pairs in defMON, GoatTracker 1 and 2, and SID-Wizard programs. A missing
player component leaves the other components available. sidlifter
passes these tables to the C backend through `cgen.Output(layout=..., outline=True)`.
Outlining keeps shared player logic in helper functions.
The backend names whole allocations and verified views while preserving the
physical storage. `info["memory"]` maps C storage names to inclusive address
ranges. `info["layout"]["storage"]` maps original allocation names to their
tracker names and `info["layout"]["views"]` gives each view's machine address.
The C64 device model combines sidlifter's read and timing behavior
with the canonical register metadata and mirrors from Deity Informant's
`c64` profile. That profile records Vagrant Moses register names, including
the CPU port and direction register, and the masks of packed SID fields.
SID voice groups use the selector name `voice`. The profile and the SID
discovery reports share the `regnames.value_part` definitions for frequency,
pulse width and filter cutoff. Each byte carries the logical width, bit
position and register mask. The generated `io_bus_read` and `io_bus_write` macros
route bus cycles through the same host callbacks as ordinary I/O.

`python -m sidlifter.tabletruth score TUNE...` prints deity-informant's verdicts against the truth:
each table play indexes (the table holding a site's lowest access) is `exact` when one object
spans it, else `missing`, `split`, `merged`, `early`, `late`, `short` or `long`; and the
overruns that are inside the site's table (`false`), unreported reads past it (`missed`), and
reads past it whose reported reach falls short of the furthest byte they read, or whose
overrun entry the truth contradicts, code or self-modified or volatile where the truth has a
table (`wrong`). `tests/test_tabletruth.py` checks every tune's truth against its
image and its source, every table's verdict and every overrun kind; today's differences are
strict expected failures (`KNOWN`, `KNOWN_OVERRUNS`).

## Table layouts

`python -m sidlifter.tabletruth export TUNE... [--out DIR]` writes a tune's truth as
deity-informant's declared layout (its docs/extents.md, *Declared tables*) to
`out/declared/<tune>.json`: each table (an `addr_table` as its two halves) with its record stride
(a `words` table's 2), fields and addressed views, the truth's `blocks`, and as `overruns` each
of play's sites (from its certified run facts) reading past its true table (`home_at`) but
those inside a block. deity-informant reports a declared overrun its own placement contradicts,
or an overrun not declared, as a diagnostic.

The lift takes its table layout from `--tables` (`sidlifter/transliterate.py`,
`sidlifter/liftcheck.py`) or `TABLES` (`make`, relative to the tune's directory):

| Value | Layout |
| --- | --- |
| `detected` (default) | the tables deity-informant detects from play's run facts |
| `none` | no table detection: no extent object, every indexed access reads the region |
| a path | the declared layout in that JSON file |

`python -m sidlifter.tablecompare TUNE... [--modes detected,oracle,none] [--frames N] [--jobs J]
[--json PATH]` lifts each tune once per layout (`oracle` the tune's export; a mode may also be a
path) into `out/tablecompare/<tune>/<mode>` and prints per tune the layouts side by side:
extent objects, overrun sites and declared diagnostics; liftcheck's unbounded accesses,
unmirrored stores, overruns on the original, orbit, sidtrace and `-Werror` (`liftcheck.check`); the readability
census of the one-file lift as `make readability` reads it (raw-memory, opaque-name, opacity,
cognitive complexity, size, locals, gotos, effect-in-condition, assignment-in-if, raw-hardware,
status-call); the bytes of its PRG built as `make` builds `build/gen.prg`; then each layout's
diagnostics and overrun sites, each with its extent, the addresses past it and the last byte its
proven index reaches. A difference
between `detected` and `oracle` is detection's; one that remains under `oracle` is the lift's.

## Scoring layout maps

`sidlifter/layoutscore.py` runs `sidlifter/layout.py` (`--jobs J` processes,
maps cached by file md5 under `out/layoutscore`) and validates the maps three ways:

```bash
python -m sidlifter.vtools build && python -m sidlifter.gtruth           # out/gtruth fixtures
pysidid -m "$HVSC" --json out/hvsc.sidid.json         # player groups
python -m sidlifter.layoutscore truth [--json OUT]                   # vs ground truth
python -m sidlifter.layoutscore consistency [--sidid out/hvsc.sidid.json] [--players P...]
python -m sidlifter.layoutscore sidreloc [--sidid out/hvsc.sidid.json]
```

### Ground truth

Each fixture's truth record and map become items per kind; a predicted item is a true
positive when it matches some truth item, a truth item is recalled when some prediction
matches it. Every match needs overlapping spans (`extent`, else `base` and `size`; the truth's
`addr` and `size`):

| Kind | Truth | Prediction | Also required |
| --- | --- | --- | --- |
| `words` | `words` regions | `word` | |
| `pointers` | `pointers` regions, and `p, p+1` for each `(zp,X)`, `(zp),Y` or `JMP (a)` operand `p` in code | `pointer`, interleaved `address_table` | |
| `tables` | `addr_table` (low half span) | split `address_table` (first to last entry's low byte) | operand bases at one offset from both labels: `lo - addr == hi - hi_addr` |
| `records` | `records` | `record` | equal stride; field offsets (mod stride) among the truth's |
| `arrays` | every other region of more than one element (each `addr_table` half; stride 1, 2 for `words`/`pointers`, a record's stride), not pointed at | `array` | stride a multiple of the truth's, at a truth field offset |
| `parallel` | `parallel` | `parallel_array` | one shift puts two member bases on truth member addresses |
| `targets` | regions with `target_of` | `targets` values of pointers and tables | the same address |
| `bytes_lo`, `bytes_hi` | the `lo`/`hi` bytes of data `refs` (both bytes of a 2-byte `addr`) | `layout.address_bytes` in the image | the same address |

Predictions are judged only in zero page or the image (the truth declares nothing else) and
never in device ranges. `reached` counts the truth items with a byte in the map's `accessed`
runs, and `recall_reached` is recall over those: a run that never touches a table cannot
recover it.

### Consistency

Pairs of tunes: each fixture song's `base` with its `w2000` variant, and with `--sidid`
consecutive tunes (in path order) of each SIDId group whose name starts with one of
`--players` (default `GoatTracker_V2`, `JCH_NewPlayer`), grouped by the most specific name
(versioned sub-signature). The two tunes' instructions (executed `starts` and the regions'
evidence addresses) are aligned by opcode sequence in address order
(`difflib.SequenceMatcher`), which is relocation-invariant. A region corresponds when the
other map has a region of its kind with evidence at an aligned instruction; of those,
`same_shape` have equal kind, stride, fields and words (for parallel arrays and split tables,
whose member offsets the data decide, the field widths and word count), and `same_place`
have equal `base - operand` at an aligned evidence instruction (`placed`: regions with
instruction evidence, parallel arrays apart). Shares are over both tunes' memory regions.

### sidreloc

For the fixtures' `base` and `w2000` tunes and every grouped HVSC tune, `sidreloc.relocate`
(one page) against the map's implied high bytes in the image (`address_bytes`):
`sidreloc` counts its high bytes outside the executed instructions (code operands are not
layout), `both` the shared ones, `static` the map's high bytes sidreloc keeps unchanged and
`undecided` those it leaves open (`?`, `.`, or unlisted). Precision is `both` over the map's
high bytes sidreloc decided; recall is `both` over sidreloc's.

### Results

These are of deity-informant's former recovery from 1000 observed play calls, not yet re-scored
on darc-cyty's certified layout. Each tune's start song; 14 GoatTracker 2.77 example songs in each variant,
and the HVSC tunes SIDId names `GoatTracker_V2*` or `JCH_NewPlayer*` (PSID with a play routine;
every one mapped). The `base` and `w2000` scores are identical, count for count:

| Kind | Pred | TP | Precision | Truth | Recall | Reached | Recall (reached) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| words | 6 | 0 | 0.00 | 0 | - | 0 | - |
| pointers | 14 | 14 | 1.00 | 14 | 1.00 | 14 | 1.00 |
| tables | 28 | 28 | 1.00 | 28 | 1.00 | 28 | 1.00 |
| records | 2 | 0 | 0.00 | 57 | 0.00 | 57 | 0.00 |
| arrays | 301 | 287 | 0.95 | 366 | 0.80 | 364 | 0.81 |
| parallel | 39 | 29 | 0.74 | 53 | 0.57 | 53 | 0.57 |
| targets | 133 | 133 | 1.00 | 458 | 0.29 | 203 | 0.66 |
| lo bytes | 202 | 202 | 1.00 | 731 | 0.28 | 231 | 0.57 |
| hi bytes | 202 | 202 | 1.00 | 458 | 0.44 | 133 | 0.98 |

- Records: the player's reset loop (`sta mt_chnsongptr,x` for `x` = 41 down to 0) is a
  stride-1 sweep over the stride-7 channel records. Layout merges overlapping aggregates
  whose strides divide each other into the gcd, so one stride-1 array covers all four record
  groups and no records are left. Those arrays are also most of the `arrays` false positives.
  The other two predicted records are stride-3 readings of the filter tables, where the index
  only took multiples of 3.
- Words: every predicted word is a channel's `freqlo`/`freqhi` field pair, which a carry chain
  makes one 16-bit value. The source declares these as separate `.BYTE` record fields, so the
  truth has no words.
- Parallel false positives: the filter time/speed tables, which the truth leaves unpaired
  because their declared lengths differ, and groups of channel records, which the truth's
  `parallel` (equal-length byte regions only) does not model.
- Recall of targets and address bytes is limited by coverage: patterns and table entries the
  run never touched. Missed low bytes the run did reach are mostly the effect jump tables
  (`addr_lo`, high byte in code).

Consistency (share of both tunes' memory regions; `same_place` over `placed`):

| Group | Pairs | Regions | Corresponding | Same shape | Same place |
| --- | --- | --- | --- | --- | --- |
| fixtures base/w2000 | 14 | 780 | 1.000 | 1.000 | 1.000 |
| GoatTracker_V2.x | 7679 | 456580 | 0.860 | 0.770 | 0.981 |
| JCH_NewPlayer_V20 | 1723 | 188290 | 0.942 | 0.889 | 0.984 |
| JCH_NewPlayer_V14 | 712 | 73175 | 0.955 | 0.894 | 0.955 |
| JCH_NewPlayer_V15 | 310 | 28060 | 0.921 | 0.855 | 0.976 |
| JCH_NewPlayer_V17 | 232 | 19580 | 0.950 | 0.916 | 0.939 |
| JCH_NewPlayer (unversioned) | 118 | 10760 | 0.667 | 0.621 | 0.977 |
| other JCH_NewPlayer versions (V0x-V19) | 566 | 53566 | 0.953 | 0.908 | 0.951 |

`GoatTracker_V2.x` covers every 2.x release and its assembly options, and consecutive tunes
need not share the player build.

sidreloc (high bytes; precision over the bytes sidreloc decided):

| Tunes | Relocated | Layout | sidreloc | Both | Static | Undecided | Precision | Recall |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| fixtures | 28 | 404 | 1152 | 404 | 0 | 0 | 1.000 | 0.351 |
| GoatTracker_V2 | 7243 | 141491 | 445470 | 139940 | 353 | 1198 | 0.997 | 0.314 |
| JCH_NewPlayer | 3584 | 60500 | 267212 | 47719 | 8 | 12747 | 0.999 | 0.179 |

537 HVSC tunes did not relocate (`bad header` 231, `invalid range` 225, `verification failed`
66, `no solution` 13, `cycles exhausted` 2). sidreloc emulates every subtune, while the map
covers one song, which bounds recall.

## Tests

`tests/test_vtools.py` covers the parsers without Docker; `tests/test_vtools_docker.py` runs the
image (skipped unless it exists, or `GI_VTOOLS_BUILD=1` builds it): the listing matches the image,
the relocated variant has the base layout shifted by its load delta, sidreloc's high bytes are
truth high bytes, and SIDId names the packed tunes `GoatTracker_V2.x`. CI runs both in the
`vtools-integration` job. `tests/test_layoutscore.py`
checks the matching rules, and on one program assembled at two load addresses exact scores,
full correspondence and sidreloc agreement (sidreloc stubbed).
