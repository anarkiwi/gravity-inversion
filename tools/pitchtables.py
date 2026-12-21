"""Check logical frequency views using the observed lanes and materialized image."""

from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from pysidtracker.notefreq import NoteFreqTable, is_octave_ramp

import cflow
import geometry

OCTAVE = 12


@lru_cache(maxsize=128)
def pitch_run(lo, hi):
    """Maximal ascending span with a rounded octave for every pitch class."""
    table = NoteFreqTable(hi=list(hi), lo=list(lo))
    values = np.fromiter((table.freq(i) for i in range(len(table))), dtype=np.int32)
    if len(values) < 2 * OCTAVE:
        return None
    # Rounding two measurements of x and 2*x allows integer differences of -1, 0 or 1.
    fits = np.abs(values[OCTAVE:] - 2 * values[:-OCTAVE]) <= 1
    edges = np.flatnonzero(np.diff(fits, prepend=False, append=False))
    spans = []
    for start, end in edges.reshape(-1, 2):
        if end - start < OCTAVE:
            continue
        stop = end + OCTAVE
        data = values[start:stop]
        if data[0] > 0 and np.all(np.diff(data) > 0):
            spans.append(
                (int(stop - start), int(start), is_octave_ramp(table.hi[start:stop]))
            )
    if not spans:
        return None
    count, start, ramp = max(spans)
    return {
        "count": count,
        "start": start,
        "octave_checks": count - OCTAVE,
        "high_ramp": ramp,
    }


@dataclass
class Views:
    """Affine subscript forms and the physical byte spans backing their macros."""

    unit: cflow.Unit
    defs: dict
    origins: dict
    initial: dict

    def __post_init__(self):
        self.form = geometry.affine(self.defs)

    def lane(self, node):
        """An index identity, signed stride, offset and bytes from one field."""
        base, index = node["inner"]
        pointer, expr = self.form(base), self.form(index)
        if not pointer or not expr or not expr[1] or pointer[1] != 1:
            return None
        name = self.unit.globals.get(pointer[0], {}).get("name")
        data = self.initial.get(name)
        if not data or pointer[2] < 0:
            return None
        key, stride, offset = expr
        size = self.origins.get(self.unit.src(base).strip("() ") + "_LEN", len(data))
        start = pointer[2] + offset % abs(stride)
        return key, stride, offset, data[start : pointer[2] + size : abs(stride)]

    def pitch(self, pair):
        """Validate a common progression of indices through the two byte views."""
        low, high = map(self.lane, pair)
        if not low or not high or low[:2] != high[:2]:
            return None
        stride = abs(low[1])
        delta = high[2] // stride - low[2] // stride
        lo, hi = low[3][max(-delta, 0) :], high[3][max(delta, 0) :]
        n = min(len(lo), len(hi))
        run = pitch_run(lo[:n], hi[:n])
        if run:
            lanes = [low[2] % stride, high[2] % stride]
            offsets = [
                lane + stride * (run["start"] + max(skip, 0))
                for lane, skip in zip(lanes, (-delta, delta))
            ]
            return dict(run, stride=stride, lanes=lanes, offsets=offsets)
        return None
