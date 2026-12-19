# Scope of the run facts

Play's run facts (awhbitahl's `runfacts.certify`) are held over a scope: the calls of play
they describe. `tools/runscope.py` decides it for every tool that certifies, from what the
caller asks:

| Asked | Scope held | awhbitahl |
|---|---|---|
| `--scope length` | each song's documented length in calls | `certify(..., calls=[N per state])`: those calls played, no claim past them; each record has `form` `played` and `scope` `{"calls": N}` |
| `--scope forever` | every call | `certify(...)`: a proof of all calls, or `Unproven` |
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
| `tools/transliterate.py` | `scope ...` in its summary line; `info["scope"]` |
| `tools/stages.py` | a `scope ...` line; `scope` in `stamp.json` and `facts.json`, and each certificate record's `form`, `kind`, `calls` and `scope` |
| `tools/why.py` | a `scope ...` line after `origin`; `scope` in `--json` |
| `tools/stagediff.py` | `scope A -> B` where the two snapshots' scopes differ |
| `tools/ask.py`, `tools/reprocheck.py` | `; scope ...` ending the answer's line; a reproduction set's entry may hold `"scope"` and `"calls"` |
| `tools/ledger.py`, `tools/layout.py` | `scope` in the JSON and the printed line |
| `tools/proofsurvey.py` | `scope` in the `certificate` stage; the summary counts tunes by scope |
| `tools/orbitflow.py` | `coverage.scope` and `coverage.calls` |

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
