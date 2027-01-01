"""Check logical frequency views using the observed lanes and materialized image."""

from dataclasses import dataclass
from functools import lru_cache

from pysidtracker.notefreq import frequency_span

from sidlifter import (
    cflow,
    geometry,
)

pitch_run = lru_cache(maxsize=128)(frequency_span)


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
        return key, stride, offset, data[pointer[2] : pointer[2] + size]

    def pitch(self, pair):
        """Validate a common progression of indices through the two byte views."""
        low, high = map(self.lane, pair)
        if not low or not high or low[:2] != high[:2]:
            return None
        stride = abs(low[1])
        delta = high[2] // stride - low[2] // stride
        lanes = [low[2] % stride, high[2] % stride]
        starts = [
            lane + stride * max(skip, 0) for lane, skip in zip(lanes, (-delta, delta))
        ]
        run = pitch_run(
            low[3], high[3], stride=stride, low_offset=starts[0], high_offset=starts[1]
        )
        if run:
            return {
                "start": run.start,
                "count": run.count,
                "high_ramp": run.high_ramp,
                "octave_checks": run.octave_checks,
                "stride": stride,
                "lanes": lanes,
                "offsets": [offset + stride * run.start for offset in starts],
            }
        return None
