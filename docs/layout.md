# Memory layout recovery of a PSID

deity-informant's `layout.build` recovers a program's data layout (words, pointers, address
tables, record and parallel arrays) from its lift and the effective-address evidence of a run
([its docs](https://github.com/anarkiwi/deity-informant/blob/main/docs/layout.md)). The tools
here apply it to a PSID and export the map to Ghidra.

```bash
python tools/layout.py SIDFILE [--song N] [--calls N] [--max-cycles C] [--json OUT]
```

runs a PSID's init on the reference (`wpcorpus.flat_init`), `N` play calls (default 1000)
through awhbitahl's `trace.collect(..., ea=True)` with progress bars, lifts the play routine flat with
the device window (and extra SIDs) volatile (`wpcorpus.volatile_of`), and prints one line per
region, the conflicts and the region counts by kind (`*` and `(io)`: in a volatile range).
`tools/layout.song_layout(data, song, calls)` returns the map.

## Map

`build` returns `{"regions": [...], "conflicts": [...]}` (JSON); `tools/layout.py` adds
`tune` (`init`, `play`, `songs`, `song`, `calls`), `init_halt`, `starts` (the instruction
addresses the play calls executed) and `accessed` (`[lo, hi]` runs of the data addresses they
accessed). Addresses and offsets are integers. The region fields are deity-informant's ([Map](https://github.com/anarkiwi/deity-informant/blob/main/docs/layout.md#map)).

## Ghidra export

`tools/ghidra_layout.py` applies a map to a Ghidra program and reads back what Ghidra holds:

```bash
python tools/ghidra_layout.py SIDFILE LAYOUT.json [--out DUMP.json] [--image gi-ghidra]
python tools/ghidra_layout.py --selftest
```

imports the tune's loaded body as Raw Binary (`6510:LE:16:default`, no analysis) at its load
address, runs `tools/ghidra/ApplyLayout.java` on the map's plan, prints the counts of
planned and skipped items, each skip and every mismatch of `check(plan, dump)`, and exits
nonzero on a mismatch. Ghidra runs in place when `$GHIDRA_INSTALL_DIR` holds it (the
`gi-ghidra` image), else in the `gi-ghidra` image of deity-informant's pin
(`docker/ghidra.Dockerfile`, built on first use) as the calling user with a work dir under `out/`.
`--selftest` applies `fixture()`, a synthetic image with a region of every kind, a word
overlapping a table and an array whose field outruns its stride, and checks the dump against
both the plan and a hand-written expectation.

`plan(m, image, load)` is generic; the script creates an uninitialized block for every gap of
`$0000-$FFFF` outside the image, so zero page, RAM and I/O take labels, data and references:

| Key | Entries | Region source |
|---|---|---|
| `types` | `{name, size, fields: [{offset, type, count, name}]}` structs | `rec_XXXX_t` (fields `f<offset>`), array or table elements narrower than their stride (`arr_XXXX_t`, `tab_XXXX[_lo\|_hi]_t`) |
| `data` | `{addr, type, count, name}`, `type` `byte`, `word`, `pointer` (16-bit) or a struct; `count > 1` an array | word and pointer atoms (a pointer's 2-byte atom at its base a `pointer`), table halves or pointer entries over `layout.table_entries`, records and arrays from `layout.elements(r)[0]` |
| `labels` | `{addr, name}` | `word_`, `ptr_`, `tab_` (split: `_lo`/`_hi`), `rec_`, `arr_`, `par_` + the base in hex |
| `refs` | `{from, to}` data references | a pointer's `targets` (none for a `target_range`); each entry byte of a table to the address the image holds there, when the run wrote none and both bytes are in the image |
| `comments` | `{addr, text}` plate comments | a parallel array's member addresses |

Regions in a volatile range (`io`) get labels only. Data are applied in plan order: address
tables, pointers, words, records, arrays (each by base), so on overlap the earlier region's
data stand. The dump holds every defined data item (`addr`, `type`, `count`, `length`), the
plan's structs as Ghidra holds them, the user labels, the memory references from the plan's
sources and `skipped`: `{what, key, reason}` for each type, field (`[struct, offset]`), data
(`addr`), label, reference or comment Ghidra refused (a field past its struct's end, a
conflicting code unit), never aborting.
