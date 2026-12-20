# Reduction

Use `jennings-handler reduce` to minimize a PSID while keeping a particular
property of the gravity-inversion lift. `tools/ask.py` tests that property
and `tools/reprocheck.py` runs a set of questions against their reduced tunes.
Keep the outputs under the ignored `out/` directory because they contain tune data.

## Use

From the repository root, check the question on the input before reducing.
For example, to preserve a lift with at least one unbounded access, run

```sh
mkdir -p out/reduce
python3 tools/ask.py INPUT.sid 'unbounded>=1'
jennings-handler reduce INPUT.sid out/reduce/small.sid \
  --test 'python3 tools/ask.py {} unbounded>=1' --calls 2000
python3 tools/ask.py out/reduce/small.sid 'unbounded>=1'
jennings-handler reduce INPUT.sid out/reduce/replay.sid --replay out/reduce/small.json
```

The reducer splits the test command into arguments with shell quoting and
replaces `{}` with the candidate path. Without a placeholder it appends the
path. Exit 0 means the candidate still has the property. A timeout or any
other exit status fails the test. Use a script for pipelines or redirections.
When the test fails on the input the reducer can return the original tune.
Check the manifest's `before` and `after` costs and the final question.

The reducer's `--calls` bounds play per distinct post-init state. To bound
the lift as well, include `--calls` inside the test command. With `--metric`,
include `--cost` in an ask command that prints a numeric cost. This number
leads the comparison, followed by the sum of play calls (cap plus one for
each open state), touched image bytes, byte sum and image length.

The reducer records verified edits in `small.json`. Replay takes the original
input and the jennings-handler manifest. For the pass list, banked measurement,
cycle limits and search options see the
[jennings-handler reduction guide](https://github.com/anarkiwi/jennings-handler/blob/main/docs/ask-reduce.md).

## Questions

`tools/ask.py` delegates orbit, certificate, fact and side queries to
`jennings_handler.predicates`. It supplies the lift's own song facts, synth
result and scope. The `open` question runs the reducer's C64 measurement.

    python3 tools/ask.py SID QUESTION [--stack CMD] [--cost] [--scope S] [--calls N[,N...]]

The command exits 0 for yes, 1 for no and 2 where the question could not be asked (init or the lift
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

Numbers are decimal or `0x` hexadecimal. The synth questions use the result of
`synth.synth` recorded during the same lift that supplies `info`. A later failure
in the lift leaves that synth result available.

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
