# Players of a tune

A SID file may hold several players, a song or more each: init unpacks one to an address the
others use too, or play jumps to the song's own. `sidlifter/transliterate.py` lifts each player
apart, from the start states of its songs with the run facts certified from those states alone
(`transliterate.lifts`). A player has one C for all its songs and a header per song; a tune of
one player, as most are, has one C.

## Which songs are of one player

`transliterate.players` decides from the certified facts of each song's own runs: the
instructions its calls executed and the opcodes they fetched there
(`transliterate.instructions`), never from what memory holds.

- Two songs are of one player where most of the instructions the shorter of them runs are the
  other's too: the same opcode at the same address.
- A third song may join two that are not: the groups are those such pairs connect, which no
  order of the songs changes. One song that runs the code of two others is why they have to
  share a C.

What follows from it:

- **A patched player is one.** An opcode or operand init sets by the song leaves nearly every
  other instruction the same, and the lift holds the patched byte as a variable.
- **Another player at the same address is another.** Two programs agree on few opcodes at the
  addresses both run, by chance.
- **A dispatch is no player.** Songs that share only the jump to their own player, or its loop
  and return, share little of what they run.

One C of unlike players mixes their instructions and data at each address they share, holds
every player in every song's program, and takes the lift longer than the parts.

## Where the other players are

| | One player | Each other player |
|---|---|---|
| `transliterate.transliterate` | `(c, h, info)` | the player of `song=K` |
| `transliterate.lifts` | the only item | the next items; ``info["players"]`` lists every player's songs |
| `make` | `build/gen`, `build/songK/gen` a song | its units in the `build/songK/gen` of its songs with `overruns.json` and `song_data.json`, those songs listed in `build/players` |
| `sidlifter/hvsc_batch.py`, `sidlifter/hvsc_discovery.py` | the lift's directory | `songK/` in it, `K` the player's first song: `lift.c`, `lift.h`, `info.json` |

`sidlifter/hvsc_replay.py` and `make check` play each song from its player's C. `sidlifter/stages.py
--song K` writes the stages of the player of song `K`. The other tools of one lift read the
start song's player.
