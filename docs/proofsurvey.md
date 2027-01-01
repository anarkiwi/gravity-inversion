# Proof survey

`sidlifter/proofsurvey.py` runs GI's proof and coverage tools over a sample of the HVSC and
records how far each tune gets; `sidlifter/proofsummary.py` summarises a run.

    proofsurvey.py run OUT [--hvsc ROOT] [-n N | --all | --only FILE] [--seed S] [--songs default|all]
                           [--jobs J] [--cpu S] [--cpu-after S] [--memory GB] [--wall S]
                           [--play K] [--scope length|forever] [--calls N]
    proofsurvey.py one PSID ...
    proofsummary.py OUT

Everything goes under `OUT` (keep it in the gitignored `out/`): `index.jsonl` (each tune's
header facts), `tunes.jsonl` (one record per tune), `runs.jsonl` (each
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
under limits: `--cpu` CPU seconds from init through the run facts, `--cpu-after` for the
ledger, `--memory` GB of address space, and a
wall clock. The process sends its record as each stage starts, so a kill names the stage it
was in. By default only the start song is surveyed; `--songs all` surveys every song, the
start song first.

| Stage | Runs | Stops with |
|---|---|---|
| `init` | init of each song on sidtrace's PSID machine within its cycle limit, its start state as `transliterate.song_states` gives the lift | `init: C64 BASIC` (an RSID flagged so), `init does not return`, `play address zero` (out of the once-per-call model; the vectors init set are recorded) |
| `play` | the first `--play` calls of play from each song state, recording the I/O addresses they load | `play does not return` |
| `certificate` | deity-informant-evidence's `runfacts.certify` per distinct state over the scope held ([scope.md](scope.md): `--scope`, `--calls`, the documented lengths those of `--hvsc`), the `scope` and each state's `form`, `kind`, `closed`, `calls`, `scope`, `exact` (where the stack gives them) and seconds recorded | `refused: <reason>` (`Unproven`, its text without the entry and with numbers as `#`: `loads a volatile address at #`, `a call does not return`, `has no cover point within # calls`; `detail` the whole text), `certify: <reason>` (another error raised) |
| `ledger` | `ledger.Runs` over every song state, certified and synthetic, with its entries: union class totals, image bytes, entry kinds, synth's sides by outcome, candidate and unexplained bytes ([ledger](ledger.md)) | |

## Records

Each record holds the header facts, `stages` (each with its `seconds` and `cpu`), `reached`
(the milestones `init`, `model`, `play`, `certified`, `ledger`), `io`
(the I/O addresses the play stage loads), and `outcome` with `detail`. The
outcome is the first reason a tune stops, or `certified`. Other outcomes:

| Outcome | Meaning |
|---|---|
| `timeout` | the process passed its CPU limit (`cpu`) or the wall clock (`wall`); `killed` names the stage |
| `crash` | the process died of a signal or exit; `killed` names it |
| `memory` | a `MemoryError`, `detail` the stage |
| `tool error` | an exception no stage reports as an outcome: `error` holds the stage, type and message |

A tool error or kill after certification keeps the outcome `certified` and adds `error` or
`killed`. A rerun of `run` skips the tunes already in its file.

## Summary

`proofsummary.py OUT` prints the run log; the funnel (sampled, `init`, `model`, `play`,
`certified`, then `ledger`)
with counts and percents, and by each stratum and
`multispeed`; for certified tunes, the records' forms, the scopes held and the distributions
(count, median, 90th and 99th percentile, maximum) of calls and seconds, synth's
sides by outcome, and never-touched and unexplained bytes as
fractions of the image, the union class totals and entry kinds; the outcomes of the rest
(a kill with its stage and why), most common first, with five example paths each; the I/O
addresses play loads, by tunes, for refused
and for certified tunes; tool errors grouped by stage, type and message (numbers as `#`) with an example each.
