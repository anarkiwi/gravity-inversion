# Local CI checks

The two pytest jobs run in separate checkouts. Use the Dockerfile's
`discovery` stage with the checkout mounted at `/src` and prepare fixtures
with `make fixture` in each. Mount the verified C64 ROM directory read-only
and set `C64_ROMS` and `VAGRANT_MOSES_ROMCACHE` to its mount path.

| Target | Inputs and checks |
|---|---|
| `make -j4 test-tools` | Builds the hand players and their unoptimized versions for read tracking. Runs `tests/` with each translation grouped with its consumers and explicitly includes the PySayMe pytest gate. |
| `make -j4 test-tunes READING_ARGS=--no-reading` | Builds and compares every player and song, then runs `tunes/`. |
| `make lint readability codemetrics READING_ARGS=--no-reading AGAINST=origin/main` | Runs lint and checks the generated C and compiled code against the budgets. |

Set `PYTEST_XDIST_AUTO_NUM_WORKERS=4` for a four-core allocation and
`COVERAGE_CORE=sysmon` on Python 3.13. Each pytest job writes `.coverage`.
Copy the files to one checkout as `.coverage.tools` and `.coverage.tunes`.
Use the same container path for each checkout and the combined report.

    coverage combine .coverage.tools .coverage.tunes
    coverage report --show-missing

The separate `vtools-integration` job builds the validation tools and runs
`tests/test_vtools_docker.py` with Docker access.

## Warm runs

Use separate directories for [reference maps](footprint.md#reusing-reference-coverage)
and compiler inputs. Both caches are optional. Unset the variables for fresh
computations. Reuse a directory only with the same Python and package versions.

- `GI_FOOTPRINT_CACHE` stores the original player's coverage maps.
- `GI_LIFT_CACHE` stores the compact C units and selected header used by
  `transliterate.build`. Each entry depends on the exact player bytes, ordered
  variants, header name and song. Start a fresh directory when changing
  `transliterate.py`, `sidtrace.py`, `interrupt_lift.py` or `runscope.py`.

CI restores inputs within these version boundaries. A hit still runs the
compiler, replays the result and checks the assertions. The standard player
builds in `make check` and the readability and code metrics run independently
of the compact translation cache.
