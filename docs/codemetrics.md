# Code metrics

`sidlifter/codemetrics.py` measures each generated tune's code by what it holds rather than its
bytes: its information (alone and against a hand rewrite), its redundancy, and the bytes the
lift adds per instruction the original executes. `virtuous-cycles.toml` ratchets them as the
`codemetrics` metric, each key within a tolerance measured as compiler noise; an approved
loosening is listed in `budgets/codemetrics.accepted.json` as [readability.md](readability.md#ci)
describes for readability. They are the merge gate's size measure in place of PRG bytes
([readability.md](readability.md#prg-bytes)).

    make codemetrics [HAND=DIR] [AGAINST=origin/main]   # measure, then virtuous-cycles -m codemetrics check
    python3 -m sidlifter.codemetrics [TUNE...] [--hand DIR] --table
    python3 -m sidlifter.codemetrics [TUNE...] [--hand DIR] --sweep 3,4,6,8,12,16
    python3 -m sidlifter.codemetrics [TUNE...] [--hand DIR] --cc LABEL=CC ... [--table | --tolerance]

## Builds

The ratchet runs `sidlifter/codemetrics.py --jobs auto` with one worker per tune up to the
available CPU count. The CLI defaults to serial measurement. Use `--jobs N` to limit
concurrent builds. Compiler comparisons (`--cc`) always run serially.

Each tune is translated with deity-informant's `#line` markers (as `sidlifter/owners.py` does; a
marker printed inside a statement, which does not compile, is dropped) and built by
`transliterate.compile_prg` with `-g` and the tune's `CFLAGS_TUNE`, under `out/codemetrics/<tune>/`.
`$CC` chooses the compiler.

MOS compilation uses the same players and state headers for measurement and replay.
The compiler unrolls initialization sweeps confined to one SID register bank, so
each ordered port write can use an absolute address. A shared tail calling another
shared tail stays out of line when its signature uses byte values. For wide integers
the compiler can inline the call and avoid moving both bytes through the call frame.
The generated source keeps the host callbacks and their order on other targets.

A hand rewrite is a directory `DIR/<tune>/` of C units, the ones its `units` file names (by
file name) or else every `.c` but `cgen_trap.c`, with their headers. It is copied under the
build directory and built exactly as the translation is. `--hand` or `$CODEMETRICS_HAND`
(`HAND=` of `make`) gives `DIR`; a tune with no directory there, or no `DIR` at all, has no
hand measures and no `information` key.

## Measures

| Measure | Definition |
|---|---|
| code | bytes of the `.text` functions (sized `STT_FUNC` symbols) not defined by a player that does nothing built the same way (the C runtime and driver), except `main`, into which the player is inlined |
| compressed | bytes of the code compressed by LZMA2, preset 9 extreme, raw (no container) |
| information | compressed of the generated code over compressed of the hand rewrite's code |
| redundancy | share of the code bytes in instructions inside a sequence of 8 opcodes, operands masked, occurring more than once in the code; each function swept linearly, no sequence crossing functions |
| executed | the original's instructions that play executes over the calls of the tune's `constructs.json` (`frames` per song of `songs`) |
| insn | bytes the line table gives the original's instructions (`#line` file `6502`), per executed instruction |
| lift | bytes of the lift's artifacts per executed instruction, in total and per class: owners.py's (check, trap, access, copy, frame, runtime) and `unmarked`, translation bytes no marker names (the host unit) |

Ratchet keys, lower is better: `<tune>:compressed`, `<tune>:redundancy`, `<tune>:insn`,
`<tune>:lift`, `<tune>:lift:<class>`, and with a hand rewrite `<tune>:information`. A key the
run does not produce is reported gone, not failed, so a checkout without hand rewrites (CI)
checks every other key; `virtuous-cycles tighten` drops gone keys, so tighten with `HAND` set.

### Redundancy

The sequence length is the shortest at which shuffling each function's instructions (the same
opcodes, at random positions) leaves no repeated sequence in any tune's code, generated or
hand: repeats it counts are structure, not the opcode frequencies of 6502 code. `--sweep`
measures it (redundancy, then shuffled):

| Tune | code | n=4 | n=6 | n=8 | n=12 | n=16 |
|---|---|---|---|---|---|---|
| automatas | generated | 0.438 / 0.039 | 0.327 / 0.016 | 0.251 / 0.000 | 0.179 / 0.000 | 0.136 / 0.000 |
| automatas | hand | 0.605 / 0.048 | 0.490 / 0.000 | 0.376 / 0.000 | 0.322 / 0.000 | 0.291 / 0.000 |
| commando | generated | 0.453 / 0.000 | 0.196 / 0.000 | 0.129 / 0.000 | 0.052 / 0.000 | 0.029 / 0.000 |
| commando | hand | 0.431 / 0.008 | 0.202 / 0.000 | 0.081 / 0.000 | 0.014 / 0.000 | 0.000 / 0.000 |
| emomyst | generated | 0.546 / 0.033 | 0.336 / 0.000 | 0.238 / 0.000 | 0.158 / 0.000 | 0.096 / 0.000 |
| emomyst | hand | 0.838 / 0.246 | 0.721 / 0.003 | 0.622 / 0.000 | 0.433 / 0.000 | 0.328 / 0.000 |
| ghouls | generated | 0.494 / 0.021 | 0.375 / 0.000 | 0.324 / 0.000 | 0.258 / 0.000 | 0.203 / 0.000 |
| ghouls | hand | 0.567 / 0.098 | 0.419 / 0.000 | 0.233 / 0.000 | 0.036 / 0.000 | 0.000 / 0.000 |
| incoherent | generated | 0.379 / 0.011 | 0.187 / 0.000 | 0.092 / 0.000 | 0.080 / 0.000 | 0.030 / 0.000 |
| incoherent | hand | 0.794 / 0.187 | 0.685 / 0.000 | 0.613 / 0.000 | 0.431 / 0.000 | 0.310 / 0.000 |

## Tolerances

Each key's tolerance in `virtuous-cycles.toml` is its spread over three llvm-mos SDK releases
building the same C (generated and hand), (max − min) / min, rounded up to 0.005 and at least
0.005; a key valued 0 has none, so an artifact class appearing fails. `--cc LABEL=CC ...
--tolerance` prints the lines from a run; the SDKs are the `/usr/local/llvm-mos` trees of
`ghcr.io/anarkiwi/docker-mos-llvm-sdk` images, copied under `out/llvm-mos/<tag>/`.

## Measurements

Bytes and B/insn; awhbitahl 0.8.7, deity-informant 0.85.0, levytayshun 0.3.2
(`gi-reg:rel087-deps`) against sidlifter 74b525b's stack, awhbitahl 0.7.5,
deity-informant 0.83.0, levytayshun 0.2.0 (`gi-reg:main74b525b-deps`); llvm-mos SDK v23.4.0;
hand rewrites of the curated tunes (the lift's host and init units beside a hand play).

| Tune | stack | code | compressed | redundancy | hand code | hand compressed | hand redundancy | information | executed | insn | lift | trap | frame | unmarked |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Commando | 0.8.7 | 1964 | 1458 | 0.129 | 2031 | 1514 | 0.081 | 0.963 | 326 | 5.144 | 0.454 | 0.000 | 0.000 | 0.454 |
| Commando | 74b525b | 1964 | 1458 | 0.129 | 2031 | 1514 | 0.081 | 0.963 | 326 | 5.144 | 0.454 | 0.000 | 0.000 | 0.454 |
| Automatas | 0.8.7 | 1959 | 1428 | 0.251 | 2420 | 1484 | 0.376 | 0.962 | 534 | 3.069 | 0.386 | 0.006 | 0.148 | 0.232 |
| Automatas | 74b525b | 1959 | 1428 | 0.251 | 2420 | 1484 | 0.376 | 0.962 | 534 | 3.069 | 0.386 | 0.006 | 0.148 | 0.232 |
| Ghouls | 0.8.7 | 3080 | 2099 | 0.324 | 2810 | 1869 | 0.233 | 1.123 | 853 | 3.048 | 0.433 | 0.000 | 0.063 | 0.369 |
| Ghouls | 74b525b | 3080 | 2099 | 0.324 | 2810 | 1869 | 0.233 | 1.123 | 853 | 3.048 | 0.433 | 0.000 | 0.063 | 0.369 |
| Incoherent | 0.8.7 | 2713 | 2033 | 0.092 | 4519 | 2305 | 0.613 | 0.882 | 426 | 5.765 | 0.300 | 0.007 | 0.195 | 0.099 |
| Incoherent | 74b525b | 2713 | 2033 | 0.092 | 4519 | 2305 | 0.613 | 0.882 | 426 | 5.765 | 0.300 | 0.007 | 0.195 | 0.099 |
| Emomyst | 0.8.7 | 5154 | 3507 | 0.238 | 7607 | 3621 | 0.622 | 0.969 | 768 | 5.950 | 0.497 | 0.042 | 0.268 | 0.188 |
| Emomyst | 74b525b | 5101 | 3498 | 0.235 | 7607 | 3621 | 0.622 | 0.966 | 768 | 5.921 | 0.458 | 0.004 | 0.267 | 0.188 |

The check, access, copy and runtime classes hold no bytes in any of them. Emomyst's PRG is 45
bytes larger under 0.8.7 (8177 against 8132): its code is 53 bytes larger, 29 of them trap
bytes (3 to 32), 23 the instructions' own and 1 a frame's. Against the tolerances below,
`lift:trap` (+970%), `lift` (+8.5%) and `redundancy` (+1.2%) fail; `insn` (+0.5%),
`compressed` and `information` (+0.3%) are within them.

Spread over llvm-mos SDK v23.4.0, v23.3.0 and v23.1.0, awhbitahl 0.8.7's stack, and the
tolerance it gives (keys valued 0 under every SDK omitted):

| Key | Commando | Automatas | Ghouls | Incoherent | Emomyst |
|---|---|---|---|---|---|
| compressed | 0.0021 → 0.005 | 0.0084 → 0.01 | 0.0144 → 0.015 | 0.0089 → 0.01 | 0.0063 → 0.01 |
| information | 0.0032 → 0.005 | 0.0129 → 0.015 | 0.0209 → 0.025 | 0.0059 → 0.01 | 0.0008 → 0.005 |
| redundancy | 0.0047 → 0.005 | 0.0197 → 0.02 | 0.0254 → 0.03 | 0.0718 → 0.075 | 0.0038 → 0.005 |
| insn | 0.0059 → 0.01 | 0.0238 → 0.025 | 0.0119 → 0.015 | 0.0225 → 0.025 | 0.0090 → 0.01 |
| lift | 0.0134 → 0.015 | 0.0096 → 0.01 | 0.0110 → 0.015 | 0.0233 → 0.025 | 0.0106 → 0.015 |
| lift:trap | - | 0 → 0.005 | - | 0 → 0.005 | 0 → 0.005 |
| lift:frame | - | 0 → 0.005 | 0 → 0.005 | 0.0364 → 0.04 | 0 → 0.005 |
| lift:unmarked | 0.0134 → 0.015 | 0.0164 → 0.02 | 0.0129 → 0.015 | 0 → 0.005 | 0.0285 → 0.03 |
