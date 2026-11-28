# Proof survey

`tools/proofsurvey.py` runs GI's proof and coverage tools over a sample of the HVSC and
records how far each tune gets; `tools/proofsummary.py` summarises a run.

    proofsurvey.py run OUT [--hvsc ROOT] [-n N | --all | --only FILE] [--seed S] [--songs default|all]
                           [--jobs J] [--cpu S] [--cpu-after S] [--memory GB] [--wall S]
                           [--play K] [--calls C]
    proofsurvey.py walk OUT [-n N] [--seed S] [--cpu-walk S] ...
    proofsurvey.py one PSID [--walk] ...
    proofsummary.py OUT

Everything goes under `OUT` (keep it in the gitignored `out/`): `index.jsonl` (each tune's
header facts), `tunes.jsonl` (one record per tune), `walk.jsonl`, `runs.jsonl` (each
invocation's settings and host load average) and `summary.txt`. Only the `.sid` files are
read; the captures beside them are not used.

## Sample

The tunes are those `DOCUMENTS/Songlengths.md5` lists. Each one's header gives its facts:
format (`PSID` or `RSID`), load, init and play addresses, songs, start song, speed and flags,
and the bytes it loads. Its stratum is

| Key | Values |
|---|---|
| `format` | `PSID`, `RSID` |
| `play` | `zero` (the tune installs its own interrupt handler), `set` |
| `songs` | `1`, `2-4`, `5+` |
| `timing` | the start song's speed bit: `cia`, `vbi` |
| `size` | load bytes: `<2K`, `2-4K`, `4-8K`, `8-16K`, `16K+` |

A sample of `N` (`--all`: every tune; `--only`: the paths a file lists) is drawn with a seeded generator from each stratum in
proportion to its size, remainders to the largest fractions. After init, `multispeed` is set
where init leaves CIA 1 timer A below three quarters of a frame's cycles.

## Stages

Each tune runs in a process of its own (a forkserver child, pinned to its share of the CPUs)
under limits: `--cpu` CPU seconds from init through the certificate, `--cpu-after` each for
forcing and the ledger, `--cpu-walk` for walking back, `--memory` GB of address space, and a
wall clock. The process sends its record as each stage starts, so a kill names the stage it
was in. By default only the start song is surveyed; `--songs all` surveys every song, the
start song first.

| Stage | Runs | Stops with |
|---|---|---|
| `init` | init of each song on sidtrace's PSID machine within its cycle limit, then `postinit.run` on the machine `tools/transliterate.py` lifts from | `init: C64 BASIC` (an RSID flagged so), `init does not return`, `play address zero` (out of the once-per-call model; the vectors init set are recorded) |
| `play` | the first `--play` calls of play from each song state, recording the I/O addresses they load | `play does not return` |
| `certificate` | `forced.proven` per state within `--calls` calls, every I/O load an input, the jennings certificate's form, calls, seconds and I/O read sites recorded | `no cover point` (`Open`), `dependent on input` (`forced.Dependent`: its sites kept as `dependent`), `verify: <failed>` (the verdict's `failed`, its `detail` kept), `verify: assumed`, `certify: <reason>` (jennings raised: a call does not return, the feed does not settle) |
| `forcing` | `forced.force` per state, as `forced.report` does | |
| `walk` | `walk` only: the walk search (`walkback.Search.run`): instructions added, patches kept, unresolved guards by reason | |
| `ledger` | `ledger.ledger` with its entries found and run, as `ledger.report` does, init's classes from `ledger.init_runs` of every song: union class totals, image bytes, entry kinds, candidate and unexplained bytes | |

The stages share one set of certificates: forcing, the walk and the ledger run on the proofs
the certificate stage made. Without the walk, the ledger's search is the certificates' alone
(no patched runs).

## Records

Each record holds the header facts, `stages` (each with its `seconds` and `cpu`), `reached`
(the milestones `init`, `model`, `play`, `certified`, `forced`, `walked`, `ledger`), `io`
(the I/O addresses the play stage loads), `hardware` (`none`, `independent` or `dependent`:
the [hardware outcome](forced.md#hardware-reads)), and `outcome` with `detail`. The
outcome is the first reason a tune stops, or `certified`. Other outcomes:

| Outcome | Meaning |
|---|---|
| `timeout` | the process passed its CPU limit (`cpu`) or the wall clock (`wall`); `killed` names the stage |
| `crash` | the process died of a signal or exit; `killed` names it |
| `memory` | a `MemoryError`, `detail` the stage |
| `tool error` | an exception no stage reports as an outcome: `error` holds the stage, type and message |

A tool error or kill after certification keeps the outcome `certified` and adds `error` or
`killed`. A rerun of `run` or `walk` skips the tunes already in its file.

`walk` reruns a seeded subsample of `N` certified tunes of `tunes.jsonl` with the walk.

## Summary

`proofsummary.py OUT` prints the run log; the funnel (sampled, `init`, `model`, `play`,
`certified`, split into no hardware load and input-independent, then `forced`, `ledger`)
with counts and percents, and by each stratum and
`multispeed`; for certified tunes, the certificate forms and the distributions (count,
median, 90th and 99th percentile, maximum) of certificate calls and seconds, instructions
forcing adds, branches left one-way, strays, and never-touched and unexplained bytes as
fractions of the image, the union class totals and entry kinds; the outcomes of the rest
(a kill with its stage and why, no cover point with the search that ended it), most common
first, with five example paths each; for the tunes dependent on input, their sites by
register and what the read steers, with tunes, sites and an example path and site in
jennings' words; the I/O addresses play loads, by tunes, for refused
and for certified tunes; tool errors grouped by stage, type and message (numbers as `#`) with an example each; and
the walk subsample's instructions added, patches, seconds, ledger fractions and unresolved
reasons.
