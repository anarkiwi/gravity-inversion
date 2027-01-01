# Memory layout recovery of a PSID

deity-informant-memory's `Layout` recovers a program's data layout (tables, records, struct-of-arrays types,
pointers and split address tables) from certified run facts
([its docs](https://github.com/anarkiwi/deity-informant-memory/blob/main/docs/extents.md)). The tools here
apply it to a PSID, score it and export the map to Ghidra.

```bash
python -m sidlifter.layout SIDFILE [--song N] [--max-cycles C] [--json OUT]
```

runs a PSID's init on the reference (`wpcorpus.flat_init`), certifies play's run facts from
the state it leaves (deity-informant-evidence's `runfacts.certify`, over the calls of its [scope](scope.md)) with the device window (and extra SIDs)
volatile (`wpcorpus.volatile_of`), takes deity-informant-memory's layout of them, and prints one line per
region, the conflicts and the region counts by kind (`*` and `(io)`: in a volatile range).
`sidlifter.layout.song_layout(data, song)` returns the map.

## Map

`{"regions": [...], "conflicts": []}` (JSON) with `tune` (`init`, `play`, `songs`, `song`),
`init_halt`, `starts` (the instructions play's certified runs execute) and `accessed` (`[lo, hi]`
runs of the addresses their accesses reach). Addresses and offsets are integers. Each region
is deity-informant-memory's:

| `kind` | From deity-informant-memory | Fields |
|---|---|---|
| `pointer` | `pointers`, one per pair | `base`, `size` 2, `targets` (every value its runs take), `index` (`[least, greatest]` index added) |
| `address_table` | `address_tables` | `base`, `words` (`[[lo, hi]]` offsets of the halves), `pointers`, `stride`, `count`, `extent` and `targets` (the image's entries, where play stores none; else `written`) |
| `parallel_array` | `types` of several fields | `base` (first field), `fields` (each array's offset), `count` (records), `extent`, `words` |
| `record` / `array` | each table of `objects` | `base`, `stride`, `count`, `extent`, `size`, `fields` (offsets in a record) |

Each region's `evidence` (`ea@PC`, `ops@PC`) names the instructions of its sites.
`table_entries`, `elements` and `address_bytes` read a map's address-table entries, element
starts and implied address bytes. Scalar 16-bit words outside tables are not recovered.

## Ghidra export

`sidlifter/ghidra_layout.py` applies a map to a Ghidra program and reads back what Ghidra holds:

```bash
python -m sidlifter.ghidra_layout SIDFILE LAYOUT.json [--out DUMP.json] [--image gi-ghidra]
python -m sidlifter.ghidra_layout --selftest
```

imports the tune's loaded body as Raw Binary (`6510:LE:16:default`, no analysis) at its load
address, runs `sidlifter/ghidra/ApplyLayout.java` on the map's plan, prints the counts of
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
| `data` | `{addr, type, count, name}`, `type` `byte`, `word`, `pointer` (16-bit) or a struct; `count > 1` an array | word and pointer atoms (a pointer's 2-byte atom at its base a `pointer`), table halves or pointer entries over `table_entries`, records and arrays from `elements(r)[0]` |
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
