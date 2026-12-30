# Merge checks

Require a green GitHub workflow and a successful offline library run on the same
revision. GitHub builds the compiler image, verifies the ROMs, runs lint and
`make test-public` with networking disabled. This runs the tool tests except
those explicitly marked `local_library`. The hosted report shows partial coverage.

For the offline run install the compiler and development dependencies, set
`C64_ROMS` and `VAGRANT_MOSES_ROMCACHE` to a local ROM directory, and make
the existing `gi-vtools` image available. Supply the originals pinned by
`tunes/*/Makefile` and the song lengths pinned by `common.mk` under `fixtures/`.
The hash-pinned archive from `fixtures.toml` must be available in `fixtures/`
or the local fixture cache. The layout tests also require the release archives
listed by `pygoattracker.gt2sources.ARCHIVES` in `$PYSID_TUNECACHE/archives`
or in the local fixture cache. Set `HVSC_ROOT` to the local C64Music tree for
the Soundmonitor test. Keep these inputs outside Git and Docker build contexts.

    make test-library READING_ARGS=--no-reading AGAINST=origin/main

This verifies each input, checks replay for every player, runs all tool,
validation-image and tune tests together with the coverage gate, then checks
the readability and code metrics against the base branch. No test selection
filter is applied. To diagnose the suites independently use `make test-tools`
and `make test-tunes` in separate checkouts and combine their coverage files.

## Warm runs

Use separate directories for [reference maps](footprint.md#reusing-reference-coverage)
and compiler inputs. Both caches are optional. Unset the variables for fresh
computations. Reuse a directory only with the same Python and package versions.

- `GI_FOOTPRINT_CACHE` stores the original player's coverage maps.
- `GI_LIFT_CACHE` stores the split C units and selected header used by
  `transliterate.build`. Each entry depends on the exact player bytes, ordered
  variants, header name and song. Start a fresh directory when changing
  `transliterate.py`, `sidtrace.py`, `interrupt_lift.py` or `runscope.py`.

A hit still runs the
compiler, replays the result and checks the assertions. The standard player
builds in `make check` and the readability and code metrics run independently
of the translation cache.
