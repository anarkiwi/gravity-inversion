# Reduction

`tools/reduce.py` turns a PSID that shows a problem into a cheaper PSID that still shows it.
The problem is whatever a test command says it is; `tools/ask.py` asks the narrow questions
tests are made of, and `tools/reprocheck.py` asks a set of them of their reduced tunes.

Reduced tunes hold tune data: write them under `out/`, which is ignored, and never commit them.

## Use

    python3 tools/reduce.py PSID out/reduce/NAME.sid --test CMD
        [--metric] [--calls N] [--max-cycles N] [--mean-cycles N] [--passes A,B,...]
        [--voices N]
        [--timeout S] [--seed N]
    python3 tools/reduce.py PSID OUT.sid --replay out/reduce/NAME.json

It writes `NAME.sid`, the manifest `NAME.json` and the last candidate tested under
`NAME.work/`. SIGINT or SIGTERM stops the reduction and writes the best tune so far, the
manifest marked `interrupted`.

## The test command

`CMD` is a shell command. The candidate's path replaces `{}` in it, or is appended where it
has none. It exits 0 while the problem shows and anything else where it does not. It runs in
the directory `reduce.py` runs in, so it may name any interpreter, virtual environment,
branch checkout or Docker image; the reducer needs none of them. A run longer than
`--timeout` seconds counts as failed; this is the one input that is not deterministic.

With `--metric` the test also prints a line `reduce-cost: NUMBER`, which leads the cost.

A test names one construct, fact or count, not a class of them, so that the reduction cannot
swap the problem for another of the same class.

## Cost

A candidate is measured in process before the test runs: init per song, then play called
from each distinct start state until its memory outside the volatile ranges repeats, with
awhbitahl's `MPU.orbit`.
`--calls` bounds the calls per state, `--max-cycles` the cycles of one call and `--mean-cycles`
the cycles of a call on average, checked over the first 64 and 2048 calls before all are run.
A candidate whose init fails, or whose play jams, loads a volatile address, does not return
within the cycle cap or exceeds the average, is rejected there.

The cost is compared field by field:

| Field | Value |
|---|---|
| `metric` | the test's `reduce-cost` with `--metric`, else 0 |
| `calls` | calls of play to the whole state's repeat, summed over the start states; the cap plus one for a state still open at the cap |
| `touched` | image bytes play loads, stores or executes over those calls |
| `weight` | sum of the image's bytes |
| `size` | image bytes |

A candidate is accepted where the test passes and its cost is lower. Without `--metric` the
test runs only on candidates that already cost less. Where the problem needs an orbit longer
than the cap, `calls` stays at the cap and the later fields carry the reduction; a test that
prints the number that makes the problem expensive gives it a better lead.

## Passes

A pass reads the current tune's measurement and proposes candidates; the driver searches each
proposal as a set halved on failure (delta debugging), as ordered alternatives, or by
bisection from the largest cut. The passes run in order, again until a round accepts nothing.
`reducepasses.PASSES` maps names to passes and `DEFAULT` orders them; a new pass is an entry.

| Pass | Candidates |
|---|---|
| `one_song` | the header's song count bisected down; then, where at most 8 songs are left, one song alone, another than the first reached through a five-byte stub appended to the image that loads its number and jumps to init |
| `inert` | image bytes neither play nor init touches become 0: all at once, else in halves down to a 32nd of them |
| `voices` | one voice takes another's entries of every per-voice song data table (a table one load site reads at `--voices` evenly spaced bytes) |
| `sequences` | the end marker of a song data table, the last one or two bytes a load site reads of a contiguous run, written earlier in each sequence it ends: all sequences emptied at once, then each bisected |
| `counters` | the bytes counters are reloaded from take smaller values: for a store to a cell some `DEC` counts down, the operand of the immediate load before it, else the song data byte loaded last before it |
| `trim` | trailing zero bytes neither play nor init touches leave the image |
| `slice` | experimental, not in the default order: executed instructions become NOPs, each call, then the others in halves down to a 32nd of them, with no dependence information; it needs `--metric`, or a cut that lowers the bytes touched |

Song data is the image bytes play loads and neither stores nor executes, init's stores
excluded; a table is the song data one load site reads. A byte is only rewritten to a value
its table already holds, or to a smaller counter value.

`--seed` other than 0 shuffles the order of set searches; a reduction is a function of the
input, the test's answers, the caps, the passes and the seed.

## Manifest

`NAME.json` holds the input path, test command, caps, passes, seed, cost `before` and `after`,
whether the final orbit is `closed`, the candidates measured and tests run, the output's
SHA-256 and each accepted change in order: its `pass`, the cost reached, `header`
(`{field: [old, new]}`) and `bytes` (`[address, old, new]`, `null` for a byte one image
lacks). `--replay` applies a manifest to its input and fails where a byte differs.

## Questions

    python3 tools/ask.py SID QUESTION [--stack CMD] [--cost] [--scope S] [--calls N[,N...]]

exits 0 for yes, 1 for no and 2 where the question could not be asked (init or the lift
fails, the stack lacks what the question reads), and prints one line with what it found,
ending `; scope ...`: the calls its facts hold over ([scope.md](scope.md)). A reduced tune
has no documented length: `--calls` gives its count, and reaches the other stack too.
`--cost` adds a number as `reduce-cost`: the count a counting question found, the calls of
`open`, and for the synth questions the frontier sides synth worked on. `--stack CMD` runs the question under another
install: `CMD` is a command prefix that runs Python there with this repository at the same
path. `tools/awstack.sh AWHBITAHL CMD...` is one: the stack image (`$IMAGE`) with an
awhbitahl checkout, its native module built, first on `PYTHONPATH`, or with `-` for the
checkout an image of `tools/stackimage.sh` with its own awhbitahl ([scope.md](scope.md#stack-images)).

`--unlike CMD` asks again under the stack `CMD` and answers yes only where that stack says no:
the test of a reduction for a defect one build has and another has fixed, which keeps the
reduced tune from showing something the fix does not touch.

`--snapshot DIR` also writes the stages the stack's own tools read: `facts.pkl` (the certified
`Facts`), `synth.pkl` (the `Synthesized`) and, where deity-informant has `cgen.info_json`,
the lift's `info.json`. `tools/stages.py` writes the same files from one lift with every
other stage's product ([triage-tools.md](triage-tools.md)).

| Question | Yes where |
|---|---|
| `open[:CALLS]` | some song's whole state does not repeat within `CALLS` calls of play |
| `count:KEY>=N` | some state's certificate record holds `KEY` (`calls`, `feed`, `cells_open`, ...) of at least `N` |
| `form:ROUTE` | some instruction is proven by `ROUTE` (`closure`, `certificate`, ...) |
| `refused[:REASON]` | certification raises `Unproven`, its text holding `REASON` |
| `fact:KIND:PC[:ADDR][@song\|@synthetic]` | the facts hold the `executed` instruction, or the `load` or `store` (of `ADDR`) at `PC`; `@synthetic`: only the synthetic facts do |
| `side:BRANCH-TARGET=OUTCOME` | synth's outcome of the side |
| `varied-unproven[:ADDR,...]` | a synthetic run changes a byte that only stores `synth.unproven` names write |
| `stray-read[:LEVEL[:PC,...]]` | a `(zp),Y` load of the synthetic facts reads outside what the song set reads: `pointer` (default) its address outside the reads through that pointer and its pointer value one the songs' loads at that instruction never use (an advancing pointer, or a read past a terminator through a song's own pointer, is the original's), `reach` its address against the reads through that pointer, `base` its base against the same, `site` its address against that instruction's reads |
| `copy-asymmetry[:BRANCH,...]` | a side a run closed (of synth's last pass) has a copy (`synthcopies.copy_of` of its chain) whose corresponding side is `open` or `unread` (neither closed nor proven `unreachable`): of a relative branch the side the same displacement on, of a transfer through an absolute or indirect operand the side to the same target |
| `unbounded[>=N]`, `unmirrored[>=N]` | the lift's `info` holds that many |

Numbers are decimal or `0x` hexadecimal. The synth questions lift as
`tools/transliterate.py` does and stop at the lift's call of `synth.synth`.

### In jennings-handler

`jennings-handler ask SID QUESTION` asks `open`, `count`, `form`, `refused`, `fact` and `side` of
its own run, and also `origin:QUERY=KIND`. Its exit statuses mean the same, and so do
`--stack`, `--unlike`, `--cost` and `--calls`; a documented length comes from
`--songlengths FILE`. Two questions differ: a bare `fact:` asks only the certified facts, and
`@synthetic` asks whether the synthetic facts hold the fact, not whether only they do.
`jennings-handler reduce SID OUT --test CMD` is the reducer with the default passes and a
manifest that `--replay` replays. It has no `slice` pass and no `--voices`. Both start
init on a flat machine, so they refuse a tune whose init waits on the raster
(jennings-handler#51). Until that is fixed, `tools/ask.py` and `tools/reduce.py` keep these
questions and the reducer. The synth-defect questions (`varied-unproven`, `stray-read`,
`copy-asymmetry`) and the lift's counts (`unbounded`, `unmirrored`) are asked only here.

## Reproduction sets

    python3 tools/reprocheck.py out/repro/repro.json [--stack [LABEL=]CMD | --awhbitahl DIR]...

The set is a JSON list of `{"name", "sid", "question"}`, `sid` relative to the file; an entry
with `"informational": true` is reported and not judged, and one with `"calls"` (a count, or
a list of one per start state) or `"scope"` is asked over that scope. Each entry prints
`[LABEL] NAME: present|absent|unasked (SECONDS) QUESTION: finding; scope ...`, per stack where several
are given; tunes shared between entries are lifted once. It exits 0 only where every judged
property is absent on every stack. `--awhbitahl DIR` is the stack `tools/awstack.sh DIR python3`,
labelled by the checkout's directory name; with a stack given, the calling Python needs no
dependency.
