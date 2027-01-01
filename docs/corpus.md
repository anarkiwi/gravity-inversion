# HVSC corpus run

`sidlifter/wpcorpus.py ROOT --out DIR` runs every song of an HVSC tree once, for its full length,
and records everything the whole-program lifter's evaluation uses, so the corpus need not be
swept again. Options: `--sample N --seed S` (random tunes), `--jobs J`, `--max-cycles C` (per
init or call, default 2,000,000), `--default-length S` (default 180), `--timeout S` and
`--call-timeout S` (default 0.02 with vagrant-moses' native trace, else 0.5: tens of times the
per-call cost of every stage; wall clock
per song is `timeout + call_timeout * calls`), `--label-calls N` (default 1000; 0: the whole
song), `--backend jit|interp` (the lifted engine, default `jit`; rows record `backend` and the
native compile time `compile_ms` apart from `lift_ms` and the timed run).

## Plan

Per file: the md5 of the whole file, the header (kind, version, load/init/play, songs, start
song, flags: clock, SID models, extra SID addresses) and per song its speed bit and length
from `ROOT/DOCUMENTS/Songlengths.md5` (`--default-length` when the md5 or song is missing,
flagged `length_default`). The play rate is the VBI rate of the clock (PAL unless the clock
flag says NTSC only), or with the speed bit set the CIA 1 timer A rate from the latch the
song's init writes on the reference (`rate_src` `cia-init`), else the KERNAL's latch
(`cia-kernal`). `calls = round(length * rate)`; for interrupt-driven songs it is the length in
video frames.

## Per song

PSID with a play routine:

1. Init on the reference (`wholeprog.reference_call`, `init_halt`, `init_cycles`) and init
   facts (deity-informant-evidence's `trace.collect`) over the power-on image.
2. One vagrant-moses machine run (init and every call, sidplay's $01 per phase; natively
   where vagrant-moses has the trace, `c64.TRACE_NATIVE`) gives the play facts, the call
   records the lift is checked against and the scenario cells (`oracle` `calls`) over every
   call it ran (`calls_run`, to the first that does not return); a `--label-calls` smaller
   than that labels the first that many calls in a run of its own (flat songs only). The song
   needs the bank map when the init or play facts store to $00/$01, or an executed start
   fetches an opcode, operand or vector from a window that is not RAM under sidplay's $01 for
   that entry (`smclabel.iomap`): `bank_evidence`. A machine init that does not return skips
   the song (`init <halt>`).
3. Lift from the machine's post-init state, flat or (`banked`) through the bank map with the
   facts' bank configurations (`configs`), and `c64.check` over the records, each call
   returning to the machine's sentinel (`exact`; `outcome` `exact`, `mismatch` (`mismatch`)
   or an agreement in `stop`: `halted` at the run's last record, `interrupt` in a call the
   machine entered an interrupt in; `deopts`). A flat lift that differs replays the machine's
   device reads through the flat model (`wpcorpus.flat_evidence`) up to that call: a data
   load or store where the CPU under sidplay's $01 sees something else (`data-in-rom`,
   `store-in-ram`, ...) is bank evidence, and the song lifts banked; without one the flat
   model ran as the machine did and the mismatch stands. Timed from that state
   (`timing`): the reference over the calls run (`reference_s`, with the bank map when
   banked), then the lifted program and, for flat songs, jennings `run_to_rts` (jennings has
   no bank map) over the calls the reference ran.

RSID, or PSID without play: the machine starts the song as sidplayfp does (below), runs init and
then the tune's own interrupts for the song's frames, scanned by vagrant-moses' native `smc.Scan` (else,
as the reference, a minimal decode hook dropped once the main context is seen busy;
vagrant-moses' `tools/traceequiv.py --irq` checks they agree); `irq` records the vector path after init
(`kernal` when the KERNAL is banked in, so IRQs go through $0314, else `hardware` via RAM
$FFFE), both vectors, interrupts taken, whether init returned, and the main context's
instructions until then and the frame it first stored outside page 1 or touched I/O
(`first_busy_frame`; `idle` when it never did). The scan run's recorder labels the frames
(`oracle` `frames`); a smaller `--label-calls` labels the first that many in a second run. An idle-main song (`irq.idle`, not jammed, with interrupts) is then lifted and checked frame by
frame (below); the others are skipped with their reason: `async main` (the main context does real
work beside the interrupts), `init jam`, `no interrupts`, or `interrupt outside a frame: brk`.

### Interrupt frames

`c64host.frames` (`wpcorpus.frame_song`) treats one interrupt, from its entry to its
`RTI`, as a call. A second machine run (`frames.FrameHost`, on vagrant-moses' native `smc.Frames`) detects
every IRQ and NMI entry at the vector target the CPU took; at an entry the machine points the pushed return address at the machine's sentinel and opens a call record
(`c64.CallStream`, facts and RAM changes as for a PSID's calls), and the handler's `RTI` landing
on the sentinel closes it and resumes the interrupted pc. The record's entry state is the
registers and status the hardware pushed (`frames.ENTRY`). The lift is always banked, through the
song's ROMs (a BASIC song's patched BASIC included), one entry per entry address;
`Program.call(..., irq=True)` pushes the frame as the hardware does (PC, status with B clear, I
set) and the entry returns by `RTI` to the sentinel. A frame cut by the end of the run is dropped;
one that jams or exceeds `--max-cycles` ends it (`halted`). Frame rows have `mode` `banked`, no
`jennings_s`, and a facts record (`state` over the song's image, `entries`, `facts`).

An interrupt entered inside a frame (an NMI digi player inside an IRQ frame; one taken just
after the frame's `RTI` opens the next frame instead) is part of that frame's record: its device
accesses and RAM changes join the record in the order the machine made them, and the entry is an
event (`c64.EVENT`) of that record: instructions retired, device accesses made before it, the
entry and the registers before the interrupt. `Program.check(..., starts=, nested=)` takes
them for every frame of a record chunk in one native loop; `wholeprog.reference_call(...,
nested=)` takes the same events on the reference interpreter.

The machine takes an interrupt at an instruction boundary, and vagrant-moses' native
`smc.Frames` records it: each event has the instructions the interrupted context had retired
(`icount`), the device accesses logged so far (`pos`) and the registers. `Program.call`
runs a frame with events on the reference interpreter instruction by instruction and takes
each interrupt at its boundary, its handler on the lifted program ([deity-informant's wholeprog](https://github.com/anarkiwi/deity-informant/blob/main/docs/wholeprog.md)), so a
difference is a `mismatch` (`boundary` when the interpreter's registers or device access count
at an interrupt are not the machine's). Frames without interrupts run on the lifted code;
frame rows have `timing.interrupted`, the frames of the timed window that ran on the
reference. In PSID calls interrupts are recorded the same way by the native call queue.

A frame whose code reaches the call's return address with the interrupt's frame still on the stack
(a handler that resets SP and returns into the code the machine resumes at) ends there, as the
machine's sentinel trap ends it, whatever SP is.

Memory does not grow with the frames: the records, the entry states and the nested interrupts of
each window go to `c64.Spill`s (`FrameHost.chunks`), and the check and the timed window read them
a window at a time; the machine's own event list is cleared after each window.

The recording is native, so an NMI digi player's hundred frames per video frame cost no Python.
The run has a deterministic budget (`smc.Budget`): a frame may run `--max-cycles` cycles and
half as many instructions, the run that many per video frame; the row's `budget` is the limit
that stopped it (`none`, `unit_cycles`, `unit_insns`, `song_cycles`, `song_insns`, `jam`), a
song limit giving `halted` with stop `budget` when the lift is exact.

### Boot environment

`wpcorpus.irq_boot` builds the start (`c64.boot`) from HVSC `SID_file_format.txt` ("The SID
file environment") and libsidplayfp (`psiddrv::install`, `psiddrv.a65`,
`SidTuneBase::placeSidTuneInC64mem`). RSIDs run on the real ROMs (`c64.real_roms`), PSIDs on
the ROM-less set.

- RAM: $0000-$03FE cleared; for an RSID, libsidplayfp's booted-KERNAL image (`poweron.bin`).
  $02A6 is the video flag (1 PAL, 0 NTSC; for every PSID image too, `smclabel.sidfile`).
  $0314 is the KERNAL's IRQ exit $EA7E (the code of the driver's `irqret`) except under BASIC
  ($EA31); a PSID's BRK/NMI vectors go to the ROM-less KERNAL's JAM at $FCE2 (the driver's
  `exception`). $2D/$2F/$31 and $AC/$AE cover the load range, then the data loads.
- I/O, each access in the cycle the driver's cold start makes it (`c64.driver_io`, made from a
  trap at the CPU's first fetch after a reset to that cycle): interrupts off and acknowledged,
  $D418=$0F, CIA 1 timer A latched at $4025 (PAL) / $4295 (NTSC), raster line $137 with
  $D011=$9B for an RSID (line 0 for a PSID), then for an RSID or a CIA-speed PSID timer A
  started with its interrupt, else the raster interrupt enabled. Init's first opcode is fetched
  in the cycle sidplayfp's is (147 cycles after the reset on PAL, 145 on NTSC).
- CPU: $01=$37 for an RSID (a PSID: `iomap` of init), the song (0-based) in A; an RSID runs init
  with I clear, a PSID with I set (`sei` in place of the driver's `plp`). Init returns into code
  before the sentinel that takes the driver's path after `jsr init` cycle for cycle (`lda`,
  `beq idle`; a PSID's `cli` too), so interrupts land on the same idle-loop phase.
- BASIC flag (`basic`): the BASIC ROM's statement loop (NEWSTT, $A7AE) jumps to a hook at $BF53
  that stores the song number (0-based) in $030C before continuing the interpreter at $A7B1;
  init enters that hook, which runs the program from $0801 as RUN does.

Where sidplayfp differs from real hardware or the spec it is followed: the SID volume write, the
driver's IRQ exit, and a VBI PSID's CIA timer left stopped. Not reproduced: the driver's own
bytes in RAM, its STOP vector ($0328) and NEWSTT trap for an RSID without the BASIC flag.
`sidlifter/sidcmp.py` compares the SID register changes of interrupt-driven songs with sidplayfp
(the `anarkiwi/sidtrace` image through `pysidtracker.oracle.run_sidtrace`, with the same ROMs:
an RSID's real ROMs mounted by its `roms_dir`).

Labelling goes through `label(oracle, ...)`; it uses vagrant-moses' native SMC recorder when
installed (`label_backend` `native`), else the Python classifier.
Every labelled row has `cells` (scenario sids), `cells_first` (the call or frame each was
first seen at), `label_calls`, and `reasons` (`smc.expect.lift_reason` per cell, `lift-exact`
when the lifter can reproduce it).

## Output

- `rows.jsonl`: one row per (path, song), appended as songs finish, `song_ms` its wall time.
  Failures carry `error` (the exception, or `timeout`).
- `facts.jsonl.zst`: one zstd frame per lifted song with the post-init state as runs that
  differ from the loaded image (`[[addr, hex]]`), its registers and the facts, enough to
  re-lift or re-check without re-tracing.
- `summary.json`, `summary.md`: coverage by kind, bank evidence, `stack_private` and
  `kept_bytes`, gap reasons and top cells by songs, speed ratios and rates, lift and facts
  times (p10/median/p90), first-seen indices and the cells first seen in the last 10% of a
  capped labelling, per-stage cost (`cost_us`: microseconds per call or frame, nanoseconds per
  reference cycle), and the failure list.

A rerun skips the (path, song) keys already in `rows.jsonl` (a torn last line or facts frame
is cut off, and a lifted row whose facts were lost runs again). `--redo REASON` (repeatable) drops
the rows whose `skip` is `REASON` from `rows.jsonl` first, so they run again and are replaced
rather than duplicated (e.g. `--redo "needs the C64 BASIC ROM"` for rows of earlier runs).

## Tools

vagrant-moses' `tools/framediff.py ROOT PATH [--song N --frames N --raw --bisect]` records an interrupt-driven song's frames and shows where the first frame the lift differs in differs (entry state, interrupts, device logs of lift, reference and machine, memory); `--bisect` runs the reference interpreter alone over the recorded frames and shows the first whose memory (page 1 included) differs from the machine's.
`sidlifter/wpsong.py ROOT PATH [--song N --calls N --label-calls N --out ROW.json]` runs one song
through the pipeline in-process (for `py-spy record`, whose raw output deity-informant's
`tools/profsum.py PROFILE --within FRAME --match FRAME...` summarises). `sidlifter/corpussum.py ROWS [--paths FILE] [--diff OTHER]` prints a rows file's counts by kind, skip, mode and outcome, the non-exact songs, speedup and cost percentiles, stats coverage and the interrupt breakdown (`--diff`: outcome moves to a second file). `sidlifter/corpusequiv.py BEFORE AFTER` lists
the songs whose rows (bar `*_ms` and `timing.*_s`) or facts differ between two runs and the
`song_ms` speedup per mode. `sidlifter/factsequiv.py ROOT BEFORE AFTER [--list]` lifts each flat
song of both runs from every pairing of their post-init states and facts, attributing a change
in the lift statistics to the state or the facts.

## Decimal mode

`python -m sidlifter.decimal_scan ROOT CORPUS_DIR` lists the songs of a corpus run that execute
`ADC`, `SBC`, `ARR`, `RRA` or `ISC` with the decimal flag set. A song's facts record names the
instruction starts it executed and the RAM they ran from; only a song that executes `SED`, `PLP`
or `RTI` can have the flag set, and a PSID song with a play routine that does is run on the native
core call by call with a trace of every instruction and its flags (a banked one on flat RAM). The
records go to `--out`, the paths of the songs that ran decimal arithmetic to `--paths`, which
`sidlifter/wpcorpus.py --paths` re-runs.

## Playroutine-balanced discovery

Run [discovery](triage-tools.md#discovery) on a read-only HVSC tree. Keep the
catalog and all results local under `out/`. The catalog records paths relative
to the HVSC root. Rebuild it when the collection or signature database changes.

    python3 -m sidlifter.hvsc_discovery "$HVSC" --catalog out/hvsc.json \
        --sample 100 --seed 1 --folds 5 --fold 0 --jobs 4 --out out/base
    python3 -m sidlifter.hvsc_discovery "$HVSC" --catalog out/hvsc.json \
        --sample 100 --seed 1 --folds 5 --fold 0 --jobs 4 --out out/new --against out/base

The first invocation indexes files using `pysidtracker.sidid`. To reuse a
`pysidid -m` scan with the same absolute paths, pass `--sidid FILE` when building
the catalog. Identical SHA-256 content gets one entry. The default C analysis takes PSIDs with a play
address. To include machine-code interrupt players, build a separate catalog
with `--interrupts` and pass `--scope length` or `--calls N`. BASIC players
remain unsupported. The manifest counts excluded files by reason.

A group is the first SIDId match in configuration order. Remaining matches
form a variant profile. All unidentified files share one group. These are
proxies for player diversity. Different builds may share a label and one
routine may have several labels.

The sampler draws without replacement in shuffled rounds, one file per
nonempty group before revisiting any. Within each group it rotates through
unseen profiles by the same rule. A given sample size therefore covers the
maximum possible number of primary groups. The first draw weights each
group equally, each profile within its group equally, and each tune within
its profile equally. Increasing the sample size preserves the prefix.
`--plan` writes just the selection. To cover every group once, use the group
count as the sample size and omit the fold options.

Each group belongs to one fold by SHA-256 of its label modulo `--folds`.
Reserve a whole fold for validation and keep the fold count fixed across
experiments. Changing the seed alone can repeat players. Use separate output
directories for each run. `--scope` and `--calls` have the stage snapshot
semantics. The default holds over every call. `--timeout` bounds each lift
and its scan in seconds.

- `sample.json` records selected content, stack identity, scope, failures and
  successful counts per group. There is no replacement for a failed lift.
- Each successful digest directory contains C, a header and provenance.
  Certified play routines also save `facts.json` using
  `jennings_handler.triage.summary`. This records song and synthetic facts,
  dispatch entries, omissions and the join. Use the generated address
  queries to inspect evidence with `why.py`. Interrupt captures have
  observations only. A full stage snapshot adds per-run sources and
  layout decisions. Rescanning old C cannot supply missing facts.
- `discovery.json` keeps the raw sites, target counts and operation counts.
  In the ranking each successful tune has weight one divided by the number
  of successful tunes of its group. `breadth` sums weights once per affected
  tune. `work` sums weighted operations across sites. These describe the
  represented groups. They do not estimate how often a randomly chosen HVSC
  file has the finding.
- `delta.json` compares shapes only on common successes. Lost and gained
  lifts are reported separately. Both runs must use identical content and
  scope. A scan measures generated structure. Verify rewrites separately
  through compilation and replay.

To compare saved lifts after updating metrics, rescan both runs in order.

    python3 -m sidlifter.hvsc_discovery --out out/base --rescan
    python3 -m sidlifter.hvsc_discovery --out out/new --rescan --against out/base

### Large discovery runs

The discovery target uses the same lifter as the curated build and includes exact instruction positions.
Mount the checkout at `/src` and your read-only HVSC tree at `/hvsc`.

    docker build --target discovery -t gi-discovery .
    docker run --rm -it -v "$PWD:/src" -v "$HVSC:/hvsc:ro" -e HVSC=/hvsc gi-discovery bash

Use a catalog with interrupts enabled and the matching Songlengths.md5.
The directory below must persist for restarts. Use the same working
directory to keep report paths valid.

    python3 -m sidlifter.hvsc_discovery "$HVSC" --catalog out/all.json --interrupts \
        --scope length --plan --sample 10000 --jobs 8 --seed 1 --out out/plan
    python3 -m sidlifter.hvsc_batch "$HVSC" --catalog out/all.json --scope length \
        --seed 1 --minimum 10000 --jobs 60 --timeout 300 --out out/run

The batch runner consumes the same player-balanced order as the plan.
It continues until at least the requested number of distinct inputs have
generated C, passed Clang syntax checking and completed discovery, or
the catalog runs out. It finishes a final batch of at least one job per
worker when enough candidates remain. Failed attempts remain in the
sample. A nonzero exit signals a shortfall or a runner error.
This pass does not perform compiled replay. Follow it with the replay below: a lift
that compiles can still issue the wrong writes.

`--tunes N` lifts the next N tunes of that order once each instead, whatever fails. `--limit
SECONDS` plays each song for at most that much machine time, and for that long where no
length is documented, so no tune's scope is every call:

    python3 -m sidlifter.hvsc_batch "$HVSC" --catalog out/all.json --scope length --limit 2 \
        --tunes 10000 --jobs 20 --out out/short

`--slowest N` (default 10) lists the longest lifts, with the function most of their stack
samples were in; `slowest.json` keeps them. A lift that was stopped counts for as long as it
was sampled.

- Each digest directory has an atomic `status.json` checkpoint. A successful
  lift also has `discovery.json`, `discovery.triage.json` and the ordinary
  lift files. `seconds` is its duration and `stacks.jsonl` samples the working thread
  every second. A timeout's `stage` and `source` are the last sample's, `sampled` seconds
  in: an earlier time than the limit means a native call kept the GIL. Rerunning resumes completed attempts, including failures.
  Use a fresh directory after changing the catalog, seed, scope, analysis
  code, timeout or installed stack.
- `sample.json` records the attempted prefix, results and input identities.
  `failures.json` groups exceptions by stage and class and retains an example
  key for looking up the full diagnostic. Inspect individual messages
  before concluding that a group has a single cause.
- `triage.json` aggregates by metric and reason. Each affected tune adds
  one divided by the number of successful tunes of its primary group to
  breadth. Each partition includes a command for examining an example.
  Use the per-tune file to inspect other occurrences of the same reason.

    python3 -m sidlifter.hvsc_errors out/run

Recheck failed compiler invocations that left a C file. The resulting
`diagnostics.json` groups each file by its first Clang SARIF error ID.
Inspect the saved message and location for each digest. Timeouts, missing
SARIF reports and failures that no longer reproduce have distinct groups.

    python3 -m sidlifter.hvsc_replay "$HVSC" out/run --jobs 60

Replay every saved lift against its SID without lifting again. A play lift is linked with
the C64 driver (each [player](players.md) of the tune its own) and every song's writes are compared for at most `--limit` calls of its
scope, `--timeout` seconds per song. An interrupt lift runs in step with the original CPU.
`replay.json` holds each lift's outcome, that of its first failing song, and a play lift's
per song: `ok`, `writes differ`, `overrun rule changes the original` (the lift matches only an
original altered by its own overrun rule), `trap KIND`, `cycles`, a compile or link failure, or a
timeout, with the first call that shows it. The saved C is the readable form, which can
exceed the C64's memory where the compact build of `sidlifter/liftcheck.py` fits, so a link
failure is no verdict on the lift.

### Two stacks over one sample

    python3 -m sidlifter.hvsc_pair "$HVSC" --catalog out/all.json --out out/pair \
        --stack A= --stack B=out/candidate --tunes 10000 --seconds 10 --jobs 8 --keep B

`--stack NAME=[DIR[:DIR]]` names the directories a stack's workers import from first, the
installed packages after them: a candidate's packages, or the `site-packages` copied out of an
image, and a directory holding a `sidlifter` package where it needs other modules of that. Each tune of the player-balanced order is
lifted by both stacks in the same slot, one after the other, the order alternating by the tune's
digest, each for at most `--timeout` seconds of wall time with the worker's imports and compiled
kernels already loaded. Each lift is then built and replayed against the original as
`hvsc_replay.py` does, for at most `--calls` calls of every song and `--replay-timeout` seconds a
tune. `--seconds` holds the lift's scope, and so the replay, to that much play of each song.

- A tune whose original loads a VIC, SID or CIA register or open bus in that time is set aside
  and the next of the order takes its place. A tune run from its interrupts may load the latches
  `$DC0D`, `$DD0D` and `$D019`, which acknowledge them. Loads by the driver and the KERNAL do
  not count.
- Tunes one stack alone timed out are lifted again one at a time with `--rerun` seconds, as
  is a tune of `--also` (a path taken beside the sample) wherever it timed out.
- A stack lifts only the tunes it lacks a row of. With `--stack A=` alone the release's rows are
  made ahead, without a report; each candidate then run beside it in the same `--out` costs its
  own lifts.
- Rows are committed per tune to `results.sqlite` under the digest of every package and tool a
  stack imports: rerunning goes on, and a changed stack starts afresh. No lift cache is read.
  Tunes are lifted and built in `TMPDIR`, which should be a local disk; `--keep` copies a
  stack's C and headers to `lifts/` in `--out`. A tune whose player pysidtracker reads from
  its packer's archive needs a writable `fixtures/`, or `PYSID_TUNECACHE` set to one.
- `report.json` and the printed table pair the outcomes: `exact`, `wrong writes` (song, call,
  register and value), `trap`, `no build`, `refused`, `lift error`, `lift timeout`,
  `replay timeout`. `worse` lists every pair that got worse; `stack page` those B refuses for
  state kept on the stack page; `limited` those a limit still hides on one side; `changed` those
  with the same outcome for another reason. The exit status is 1 where `worse` is not empty.
