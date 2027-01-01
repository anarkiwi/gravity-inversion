# Profiling and scoring PSID lifts

These commands accept flat PSIDs with an explicit play address. They select
one song, use the header's load and init addresses and map every declared SID
bank through DI's C64 profile. Use the normal `sidlifter` command for the
multi-song build. Install the [native lift tools](../README.md#use) first.
Checked replay also needs a C compiler with sanitizers.

## Profile a lift

```sh
sidlifter-liftime example=example.sid --out build/ref --json build/ref.json
sidlifter-liftime example=example.sid --against build/ref --json build/next.json
```

The default uses the header's start song and certifies every play call.
Select a one-based song with `--song N`. Use `--calls N` for a fixed count
or `--scope length --hvsc DIR` for the count from
`DIR/DOCUMENTS/Songlengths.md5`. A missing length fails the measurement.
An explicit count takes precedence. See [scope](scope.md) for cadence.

The default table mode is `detected`. Compare detection, declarations and
disabled detection with `--modes detected,oracle,none --oracle DIR`.
Oracle mode reads `DIR/NAME.json` in the same format as `sidlifter --tables`.
The output directory contains `NAME/MODE/` with the generated C and header,
extents, certification facts and fold classes. A comparison checks all five
files and exits nonzero on differences or errors. Times are reported separately.
Use `--cprofile DIR` for pstats or `--pyspy DIR` with py-spy installed.

## Score a frozen workload

```sh
sidlifter-scorecard --manifest inputs.csv --root /data --out build/base --workers 4
sidlifter-scorecard --manifest inputs.csv --root /data --out build/next --workers 4 \
    --baseline build/base/measurements.jsonl
sidlifter-scorecard --input build/next/measurements.jsonl --out build/summary
```

Supply CSV columns `path,sha256,song,plays` and optionally `player`. Each
path is relative to the root. The digest covers the complete file. Use
one-based song numbers and positive play counts excluding init. Each worker
checks the digest, certifies the selected song and replays init and every
play call. Each completed measurement goes to `measurements.jsonl`.
Choose a fresh output directory for each run.

DI pairs results by digest, song and count. See
[DI lift quality](https://github.com/anarkiwi/deity-informant/blob/main/docs/lift-quality.md)
for the metrics in `summary.json` and `regressions.csv`.
