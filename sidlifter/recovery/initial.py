"""Recover byte steps and shared command decoders from generated C."""

from pathlib import Path
from tempfile import TemporaryDirectory

from c_clearly.census import Unit

from sidlifter.recovery import (
    command_cases,
    cursorrewrite,
    decoders,
    share_records,
    stream_pass,
)

C64 = Path(__file__).resolve().parents[1] / "c64"


def rewrite(source, header, header_name="lift.h", entry="cgen_play", arrays=None):
    """Analyze a private translation unit and preserve the generated header name."""
    if Path(header_name).name != header_name or header_name in ("", "..", "lift.c"):
        raise ValueError("Expected a header basename")
    with TemporaryDirectory() as directory:
        path = Path(directory) / "lift.c"
        path.write_text(source, encoding="utf8")
        (path.parent / header_name).write_text(header, encoding="utf8")
        unit = Unit(path, args=[f"-I{C64}", f"-I{C64.parent}"])
        data = cursorrewrite.rewrite(unit, entry)
    report, (data, updated) = stream_pass.analyze(data, header.encode(), arrays)
    header = updated.decode()
    data = decoders.transform(data, report)
    data, _ = share_records.transform(data, header)
    data, _ = command_cases.transform(data, header)
    return data.decode(), header
