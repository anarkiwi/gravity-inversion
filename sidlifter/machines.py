"""Extract executable machines from a single generated .c/.h pair or verify a PSID's lift."""

import argparse
from collections import Counter
import json
from pathlib import Path

from deity_informant_evidence import runfacts

from sidlifter import (
    accessors,
    condition,
    csyntax,
    machinecheck,
    machineflow,
    machinestep,
    runscope,
    sidtrace,
    transliterate,
)


def _report(families, effects, steps, text):
    """Keep state, restart, step and source references separate from per-song run data."""
    extents = csyntax.variables(text)
    for machine in families.values():
        machine["instances"] = {
            c: extents[c.split("+")[0]]
            for c in machine["cells"]
            if extents.get(c.split("+")[0])
        }
    commands = {}
    for name, step in sorted(steps.items()):
        commands[name] = {"fields": step.fields, "transitions": []}
    for es in effects.values():
        for e in es:
            commands[e["owner"]]["transitions"].append(e)
    count = Counter()
    for name, cmd in commands.items():
        cmd["transitions"].sort(key=lambda e: e["site"])
        count[
            (
                "shared"
                if name.startswith("shared_")
                else "scheduler" if name == "scheduler" else "individual"
            )
        ] += len(cmd["transitions"])
    return {"families": families, "steps": commands, "effects": dict(count)}


def extract(source, out, arrays=None):
    """Write the outlined C beside its header, with the full structural report; ``arrays`` the
    names of its state arrays (:func:`accessors.state`)."""
    source = Path(source)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    result = out / "machines.c"
    if result.resolve() == source.resolve():
        raise ValueError("source and output must differ")
    families, effects, users, consumers = machineflow.analyze(source)
    text, steps, schedule, order = machinestep.outline(
        source, effects, consumers, arrays
    )
    header = source.with_suffix(".h")
    if header.resolve() != (out / header.name).resolve():
        (out / header.name).write_bytes(header.read_bytes())
    (out / "trace.json").unlink(missing_ok=True)
    result.write_text(text, encoding="utf8")
    report = _report(families, effects, steps, text)
    report["scheduler"] = schedule
    report["order"] = order
    counts = Counter(report["effects"])
    counts["unknown"] = counts.pop("scheduler", 0)
    for stmt in schedule:
        count = len(stmt["candidates"])
        counts["shared" if count > 1 else "individual" if count else "unknown"] += 1
    report["statements"] = dict(counts)
    report["assigned"] = counts["individual"] + counts["shared"]
    report["total"] = counts.total()
    report["reads"] = [[*loc, name] for loc, name in sorted(users.items())]
    (out / "machines.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf8"
    )
    return report, users


def _lift(psid, frames):
    """A bounded play lift, retaining run-time checks if the entry has volatile inputs."""
    try:
        return transliterate.transliterate(
            psid, "gen.h", scope=runscope.Asked(calls=frames), synthetic=False
        )
    except runfacts.Unproven as exc:
        if "loads a volatile address" not in str(exc):
            raise
    load, _, play, image = sidtrace.psid_parts(psid)
    states = transliterate.song_states(psid, [sidtrace.default_song(psid)])
    c, h, info = transliterate.cgen.translate(
        sidtrace.boot_ram(psid),
        [(play, transliterate.ENTRIES[1])],
        transliterate.VOLATILE,
        transliterate.SENSITIVE,
        translation=transliterate.cgen.Translation(
            iterator=True,
            loaded=(load, load + len(image)),
            states=states,
            prologue=transliterate.ENTRIES[0],
            devices=transliterate.MODEL,
        ),
        output=transliterate.cgen.Output(header="gen.h"),
    )
    transliterate.place_state(info["headers"], info["memory"], info["state"]["fields"])
    h = info["headers"][states[0].label]
    if transliterate.ENTRIES[1] in info["status"]:
        h = transliterate.play_header(info, psid)
    return c + transliterate.HOST_REPLAYED, h, info


def check(psid, out, frames):
    """Extract, run the event log and check the PRG against the PSID."""
    out.mkdir(parents=True, exist_ok=True)
    trace = out / "trace.json"
    trace.unlink(missing_ok=True)
    c, h, info = _lift(psid, frames)
    c = accessors.bytewise(c, info)
    (source,) = transliterate.write(out, c, h, "gen.h", info=info)
    report, users = extract(source, out, accessors.state(info))
    row = machinecheck.verify(out, psid, info, frames, report["steps"], users=users)
    row["certified"] = bool(info.get("certified"))
    row["objects"] = {name: a for a, name in machineflow.song_labels(h).items()}
    row["variables"] = info.get("state", {}).get("vars", {})
    trace.write_text(json.dumps(row, indent=2, sort_keys=True) + "\n", encoding="utf8")
    return report


def main(argv=None):
    """Write a machine set, optionally requiring the same structure as a prior extraction."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("source", help="generated C, PSID or family from condition.py")
    parser.add_argument(
        "--frames", type=int, help="play calls (default documented length)"
    )
    parser.add_argument(
        "--order", action="store_true", help="include dependency layers and barriers"
    )
    parser.add_argument("--same-player", type=Path, help="require this machines.json")
    args = parser.parse_args(argv)
    prior = (
        json.loads(args.same_player.read_text(encoding="utf8"))
        if args.same_player
        else None
    )
    if args.source.endswith(".c"):
        if args.frames is not None:
            parser.error("a frame check requires a PSID")
        info = accessors.beside(Path(args.source))
        source = accessors.copy_bytes(args.source, args.out / "source", info)
        report, _ = extract(source, args.out, accessors.state(info))
    else:
        path = (
            condition.tune_path(condition.FAMILIES[args.source])
            if args.source in condition.FAMILIES
            else Path(args.source)
        )
        psid = path.read_bytes()
        frames = args.frames
        if frames is None:
            frames = runscope.documented(
                psid, sidtrace.default_song(psid), condition.HVSC
            )
        if not frames or frames < 1:
            parser.error(
                "a positive --frames count or documented song length is required"
            )
        report = check(psid, args.out, frames)
    summary = {k: report[k] for k in ("effects", "statements", "assigned", "total")}
    if args.order:
        summary["order"] = report["order"]
    print(json.dumps(summary))
    if prior is not None and prior != report:
        parser.error("machine sets differ")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
