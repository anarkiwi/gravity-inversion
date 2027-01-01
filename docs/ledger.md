# Ledger

`sidlifter/ledger.py PSID... [--json PATH] [--layout JSON] [--no-synth]` accounts for every byte of
the PSID image, per song state and in union over them. It composes library calls only:
deity-informant-evidence's certified facts of play from every song state (`runfacts.certify`, over the calls of its [scope](scope.md)), the synthetic
facts of play's frontier (`synth.synth`, skipped with `--no-synth`), their `footprint` and
`song_data`, the entries `sidlifter/entries.py` certifies, and init's runs. A byte takes the first
class that holds:

| Class | Byte |
|---|---|
| `certified` | of an instruction the song set's certified runs execute |
| `synthetic` | of an instruction only synthetic runs execute |
| `entry` | of an entry slot, or an instruction only entry calls run |
| `state` | stored by the certified runs |
| `song` | song data (`facts.song_data`): loaded, never stored, never executed |
| `init` | of an instruction init runs |
| `init_state` | stored by init |
| `init_data` | loaded by init |
| `fill` | in a run of one value, at least `FILL` bytes, of bytes none of the above holds |
| `untouched` | none of these |

The report carries the frontier sides by outcome (`synth.report`: closed, unreachable, unread,
open). The `untouched` bytes of the union are left in two lists: `candidates`, the code
dejennings' descent from init, play and the entries reaches that no run touched, and
`unexplained`, the maximal runs of the rest with a hex preview. With a layout (`--layout`, or a
gtpack layout JSON beside the PSID) the report adds, by span, the untouched bytes inside its code
range and tables, init's bytes inside a table play reads, and play's bytes outside them.

## Entries

`sidlifter/entries.py` finds the `JMP abs` slots at the load address beside init and play (dejennings'
`load_bytes` entries of kind `slot`) and certifies each from every song state with `A = 0`. A slot
whose orbit has no verified certificate is reported unproven.
