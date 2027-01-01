"""Identity of the lifter: the generated C's dependency on it (common.mk).

Each package `sidlifter/transliterate.py` lifts with, as imported (the path PYTHONPATH gives it
first), its version and a digest of its Python sources, native modules and JSON data.
`lifterstamp.py STAMP` rewrites STAMP only when the identity differs, so make regenerates
after a pin, wheel or source change and not otherwise.
"""

import argparse
import hashlib
import importlib.metadata
import importlib.util
import os
import pathlib

#: The packages the lift runs on: ``(distribution, module)``.
PACKAGES = (
    ("llvm-irbridge", "llvm_irbridge"),
    ("deity-informant-emitc", "deity_informant_emitc"),
    ("deity-informant", "deity_informant"),
    ("c-clearly", "c_clearly"),
    ("jennings", "jennings"),
    ("jennings-handler", "jennings_handler"),
    ("deity-informant-ir", "deity_informant_ir"),
    ("deity-informant-analysis", "deity_informant_analysis"),
    ("deity-informant-6502", "deity_informant_6502"),
    ("deity-informant-evidence", "deity_informant_evidence"),
    ("deity-informant-memory", "deity_informant_memory"),
    ("vagrant-moses", "vagrant_moses"),
    (None, "sidlifter.c64host"),
    ("pysidtracker", "pysidtracker"),
    ("pygoattracker", "pygoattracker"),
    ("pydefmon", "pydefmon"),
    ("pysidwizard", "pysidwizard"),
)
#: The files of a package its identity covers.
SOURCES = (".py", ".so", ".pyd", ".json")


def digest(module):
    """``(directory, sha256)`` of the sources and data of the package
    ``module`` resolves to."""
    spec = importlib.util.find_spec(module)
    root = pathlib.Path(next(iter(spec.submodule_search_locations))).resolve()
    h = hashlib.sha256()
    for path in sorted(
        p for p in root.rglob("*") if p.suffix in SOURCES and p.is_file()
    ):
        h.update(str(path.relative_to(root)).encode() + b"\0" + path.read_bytes())
    return root, h.hexdigest()


def identity(packages=PACKAGES):
    """Lines naming each of ``packages``' version, where it is imported from and the digest
    of its sources."""
    lines = []
    for dist, module in packages:
        root, sha = digest(module)
        try:
            package = importlib.metadata.distribution(dist) if dist else None
        except importlib.metadata.PackageNotFoundError:
            package = None
        version = "source"
        if package and pathlib.Path(package.locate_file(module)).resolve() == root:
            version = package.version
        name = f"{dist or module} {version}"
        lines.append(f"{name} {root} {sha}")
    return "".join(f"{line}\n" for line in lines)


def write(stamp, text):
    """Write `text` to `stamp` unless it already holds it; True if written."""
    stamp = pathlib.Path(stamp)
    if stamp.exists() and stamp.read_text(encoding="utf-8") == text:
        return False
    stamp.parent.mkdir(parents=True, exist_ok=True)
    tmp = stamp.with_name(stamp.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, stamp)
    return True


def main(argv=None):
    """CLI: write the lifter identity stamp."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stamp", help="stamp file, rewritten only on change")
    args = parser.parse_args(argv)
    write(args.stamp, identity())


if __name__ == "__main__":
    main()
