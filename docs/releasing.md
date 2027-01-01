# Releasing

`.github/workflows/publish.yml` builds the sdist and wheel, installs the wheel in a clean
environment and uploads both to [PyPI](https://pypi.org/project/sidlifter/) by trusted
publishing. The PyPI publisher is owner `anarkiwi`, repository `sidlifter`, workflow
`publish.yml`, environment `pypi`.

1. Set `version` in `pyproject.toml` and merge it on green.
2. Tag the merge commit `v<version>` and push that tag alone. The build fails where the tag and
   the version differ.

The wheel's dependencies are the pins of `requirements.txt`, the versions the tunes are
checked with.
