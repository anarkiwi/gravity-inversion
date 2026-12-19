"""What the installed stack gives, for tests of what only a later release has."""

import inspect

import pytest
from awhbitahl import runfacts

#: A test of the facts of a count of calls played, or of a record's form and scope.
aw080 = pytest.mark.skipif(
    "calls" not in inspect.signature(runfacts.certify).parameters,
    reason="needs awhbitahl 0.8.0: runfacts.certify(calls=)",
)
