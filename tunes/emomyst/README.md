# Emomyst

Hermit, SID-Wizard 1.x, SWP export (player at `$1000`, music at `$1c00`). HVSC
`MUSICIANS/H/Hermit/Emomyst.sid`.

## Data

`gen_emomyst.py` writes `build/emomyst_data.h` from the PSID:

- `MUSIC`: the SWP music data from the base init loads into X/Y (`$1c00`) to the
  end of the image. Its pointers are base-relative; `tune_init` resolves the table
  addresses from the SWP header as the original's relocator does (subtune 0
  orderlists, pattern/instrument pointer tables, chords, tempo table and tempo
  programs). Tempo effects write into the tempo table, so `music[]` is RAM.
- `TABLES`: the player's tables as loaded, `$1830-$1938`: the slowdown ADSR
  conversion tables, the exponent table, frequency high/low.
- `CODE_READ` at `CODE_READ_ADDRS`: the bytes of the player code after the tables
  (`$1939-$196f`) that 8-bit indexed reads past the frequency tables take in the
  tune and the patched variants; the tune itself reads them as frequencies, and the
  note fx branch operand `$1952` among them is written. `T()` reads an original
  address from the tables or these bytes; any other address traps (code 1).
- An offset past the end of `MUSIC` traps (code 2).

`tests/test_emomyst.py` checks per byte that the arrays hold only the original's data and
every byte it reads as data ([docs/footprint.md](../../docs/footprint.md)).

## Behaviour kept from the 6502 code

- Voice state keeps the original 7-byte bunches per voice (`ch[x + field]`), so the
  filter keyboard track reads `PITCH + $0f` (voice 3's instrument column) while no
  voice controls the filter.
- The 6502 carry is modelled where it leaks: AD/SR conversion through the slowdown
  tables, slide/portamento ends (an extra 1 added or subtracted), filter sweeps,
  pulse keyboard tracking, the vibrato amplitude lookup, the `x3` table position
  effects.
- Values the original holds in self-modified operands (filter, resonance, volume,
  cutoff, filter controller and position, instrument control, fx nibble) keep their
  load-time values across `tune_init`, which does not reset them.
- The slowdown dither counter starts at 0, so the first play call after load plays
  nothing. Slowdown, sound effects and the track-tempo orderlist effect are only
  reachable through the host API and are left out.
- The first-frame waveform writes the frequency high byte indexed by the voice offset
  instead of the pitch. A pitch at or above `$80` writes frequency `$0101`. Note `$7f`
  is a portamento like `$78`. An orderlist byte `$80-$fd` restarts the current
  pattern. Big fx `$11` stores the main tempo without its restart bit.
- The note-fx branch operand at `$1952` is mirrored into `TABLES`, since frequency
  reads with pitch `$81` reach it. The big-fx jump operand at `$19d0` (frequency low
  of pitch `$ff`) keeps its load value.

## Voice structure in the original

Play calls the track routine `$124D` with X = `$0E`, `$07`, `$00` (`$11F4-$11FE`); init loops
over the voices (`$1143-$1160`). `seq_read` (`$17C8`) picks one of three per-voice paths by X,
and the slide effects enter a shared tail at `$1AB4` with Y preset. `sidlifter/residue.py` (kind C2) checks the generated C recovers it.

## Gotos

The hand C has a goto exactly where the original branches along an edge C has no structured form
for: not a fall-through, not the arm of an if/else rejoining at its immediate post-dominator, not a
loop's single exit (`break`) or back edge (`continue`), not the procedure exit (`return`). Each is one
6502 branch, annotated with its address at the goto. The kinds here:

- a branch past a block other paths join: `done` (past the wave store `$196C`), `pitch` (past
  `$1705`), `end` (past the pitch joins), `note` (past `$12B5`);
- a second entry into a straight-line sequence entered at its top by fall-through: the arpeggio's
  `relative`/`absolute` (`$1760`/`$1764`), the filter and pulse table steps' `advance`, `set_pos`
  and `write` (both steps' `advance`, and `write` from `$1688`, have structured forms), and the frequency slide's shared add/subtract `up`/`down`/`store` (`$15BF`, `$15A4`,
  `$15CE`), each reached from the slide, portamento and vibrato decisions;
- a loop's back edge from inside a branch when the loop has other exit targets: `row` (`$1749 JMP
  $16E3`);
- a loop's second exit target: init's `next` (`$1151 BCS $115B`; the first exit is `$1158`).

Structured alternatives copy the code at the target into each source or set a flag tested later;
the goto is the original branch, adding neither code nor a test. `done` is also the 6502 tail call
idiom: `$19AB` is a subroutine the code also enters by `JMP` and fall-through.

The hand C ends `filter_prg` at `$1665` and returns; `$1665` is no procedure entry, so the
filter step's exits past `$1649-$1662` (`$1618`, `$1621`, `$1629`) are gotos in the generated C.
Likewise the hand C calls `cnt_play2` (`$1537`) and `wf_arp` (`$16D6`), entries part-way into the
sequence `$1520` falls through: `$138C JMP $16D6` enters it past the vibrato, filter and pulse
steps, and of `tick2`'s two jumps to `$1537` (`$1424`, `$142E`) one is a goto, since its third arm
reaches the exit sequence `$17BA` that post-dominates the branches instead.

## Verification

`make check` compares every SID write of the C build against the PSID under jennings
over the HVSC length and over twice that. The tests also patch the music to run
every branch arm of the player the tune never takes, except those listed as
unreachable in `tests/test_emomyst.py` (`DEAD`), and compare the C on each variant:
orderlist skips, loops to 0 and end, hard-restart gate-off, vibrato types, kept
PW/filter tables, table jumps, arpeggio NOP, chord return, high pitches, all note
fx, gate-off table pointers, every small and big fx including tempo effects.
A mutation check of `src/emomyst.c` (every single-operator and constant mutant,
against `make check` and the variant tests) leaves only equivalent mutants.

## Generated translation

`make` also builds `build/gen.prg` from the translation units `build/gen/emomyst_*.c` and `.h`, generated from the PSID by
`sidlifter/transliterate.py`; `make check` compares it over twice the HVSC length, and the tests on each
patched variant.

## Residue

`tests/test_residue.py` checks the generated C's residue sites against `tests/residue_manifest.json` ([docs/residue.md](../../docs/residue.md)); PRG sizes are in [docs/sizes.md](../../docs/sizes.md).
