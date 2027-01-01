"""Song data reads of a translated SID player, each with the state cell and SID writes after it.

Song data is the loaded bytes of no instruction that the original never writes. sidlifter/irflow.py
classifies the generated C's reads by what their addresses derive from: an event reads at a
position the player advances across calls (from the state init left in the .h), a lookup at a
value an event or lookup read. The native run (sidlifter/eventlog.c) logs each play call's read of
song data with its kind and the stores and SID writes up to the next (docs/eventlog.md).
"""

import argparse
import array
import ctypes
import json
import os
import pathlib
import subprocess
import sys
import tempfile

import numpy as np
from deity_informant_analysis.flow.graph import instruction_bytes
from pysidtracker.emu import observe_data_access
from tqdm import tqdm
from vagrant_moses import memmap

from sidlifter import (
    csyntax,
    irflow,
    irmodule,
    sidtrace,
)
from sidlifter.recovery.layout_types import pointer

HARNESS = pathlib.Path(__file__).with_suffix(".c")
DRIVER = pathlib.Path(__file__).resolve().parent / "c64"
READ, CELL, SIDW = 0, 1, 2
IO = range(memmap.IO_BASE, memmap.IO_LAST + 1)
MAXE, MAXIO = 1 << 18, 1 << 16
COLS = (
    ("kind", "ek", "u1"),
    ("site", "es", "u2"),
    ("addr", "ea", "u2"),
    ("value", "ev", "u1"),
    ("old", "eo", "u1"),
    ("copy", "ec", "u1"),
)
REC = [("frame", "i4")] + [(n, t) for n, _, t in COLS]
#: A read: its call, original address and value.
READS = np.dtype([("frame", "u4"), ("addr", "u2"), ("value", "u1")])


def song_mask(psid, starts=()):
    """Per original address, whether the PSID loads it and it is no byte of an instruction
    at ``starts`` (song data where the program never writes it)."""
    load, _, _, image = sidtrace.psid_parts(psid)
    mem = np.zeros(0x10000, np.uint8)
    mem[load : load + len(image)] = np.frombuffer(image, np.uint8)
    mask, at = np.zeros(0x10000, bool), np.zeros(0x10000, bool)
    mask[load : load + len(image)] = True
    at[list(starts)] = True
    return mask & ~instruction_bytes(mem, at)


def suffixed(h_text, suffix):
    """``{name: value}`` of the integers a cgen .h defines as ``<name><suffix>``."""
    values = csyntax.integers(h_text).items()
    return {k.removesuffix(suffix): v for k, v in values if k.endswith(suffix)}


def views(h_text):
    """``{array: (block, position)}`` of the arrays of bytes a cgen .h defines at positions of
    its data blocks (``#define X ((const uint8_t *)(B0 + 321))``)."""
    places = {k: pointer(body) for k, body in csyntax.defines(h_text).items()}
    return {
        k: (view.base, view.offset)
        for k, view in places.items()
        if view and view.offset is not None and csyntax.numbered(view.base, "B")
    }


def origins(h_text):
    """``{array: origin}`` of the blocks, regions, held spans and code span a cgen .h defines."""
    return {
        name: org
        for name, org in suffixed(h_text, "_ORG").items()
        if name == "CODE" or csyntax.numbered(name, "B", "C", "R")
    }


def block_views(h_text):
    """``{block: {byte offset: origin}}`` of the arrays a cgen .h defines at positions of its
    data blocks and of the runs of a block packed to the bytes a state needs (deity-informant's
    ``cgen.packing``): it holds each array whole, so an array's position starts a run at its
    origin, as does each run the .h lists. An object of no bytes (``X_LEN 0``: one no run of
    the state reads) holds no position."""
    org, length = suffixed(h_text, "_ORG"), suffixed(h_text, "_LEN")
    out = {}
    for name, (block, position) in views(h_text).items():
        if name in org and length.get(name) != 0:
            out.setdefault(block, {})[position] = org[name]
    defined = csyntax.defines(h_text)
    for name, body in defined.items():
        block = name.removeprefix("CGEN_").removesuffix("_LO")
        if name == f"CGEN_{block}_LO" and csyntax.numbered(block, "B"):
            positions = csyntax.literals(defined[f"CGEN_{block}_POS"])
            out.setdefault(block, {}).update(zip(positions, csyntax.literals(body)))
    return out


def element_runs(addrs):
    """``{offset: origin}`` of an array whose element ``i`` reads address ``addrs[i]``: a run
    starts wherever an element's address does not follow the one before it."""
    a = np.asarray(addrs, np.int64)
    start = np.flatnonzero(np.r_[True, a[1:] != a[:-1] + 1])
    return dict(zip(start.tolist(), a[start].tolist()))


def records(text):
    """``{array: [field]}`` of the record arrays C ``text`` declares (``struct V0 { uint8_t f00;
    uint8_t f13; }`` then ``struct V0 V0[3]``), each field one byte in declaration order.
    """
    fields = {f"struct {k}": members for k, members in csyntax.structs(text).items()}
    arrays = csyntax.sized(text).items()
    return {name: fields[kind] for name, (kind, _) in arrays if kind in fields}


def cell_offset(ref, recs):
    """``(array, byte offset)`` of a promoted variable's C lvalue (``S_8``, ``X[2]``,
    ``V0[1].f13``) over the record arrays ``recs`` (:func:`records`)."""
    element, _, member = ref.partition(".")
    name, _, index = element.removesuffix("]").partition("[")
    k = int(index or 0)
    if not member:
        return name, k
    fields = recs[name]
    return name, k * len(fields) + fields.index(member)


def _backing_runs(info, song):
    """Project array indices to address runs, concatenating state members in ABI order."""
    memory = info["memory"]
    members = info.get("state", {}).get("members", ())
    offset, out = 0, {}
    for name in dict.fromkeys((*members, *memory)):
        lo, hi = memory[name]
        if windows := info.get("windows", {}).get(name):
            lo, hi = next(iter(windows.values())) if song is None else windows[song]
        addresses = info.get("indices", {}).get(name)
        if not addresses:
            addresses = range(lo, hi + 1, info.get("strides", {}).get(name, 1))
        grouped = name in members
        symbol = "mlir_state" if grouped else name
        start = offset if grouped else 0
        out.update(
            ((symbol, start + i), addr) for i, addr in element_runs(addresses).items()
        )
        if grouped:
            offset += len(addresses)
    return out


def promoted_cells(info, song=None):
    """Map each promoted byte to its physical global and offset in the LLVM module."""
    if "memory" in info:
        return _backing_runs(info, song)
    if "inventory" not in info:
        return info.get("state", {}).get("vars")
    storage = info["inventory"]["layouts"][0]["storage"]
    return {
        (name, offset): address
        for name, row in storage.items()
        if row["kind"] in ("scalar", "field", "fields") and name == row["backing"]
        for offset, address in enumerate(row["addresses"])
    }


def regions_of(origins_, text, cells=None, tables=None):
    """``{global: {byte offset: origin}}`` (:func:`irmodule.instrument`) of the arrays at
    ``origins_``, the parts of the tables of pointers ``tables`` (:func:`pointer_tables`) and
    the promoted ``cells`` (C ``text`` declaring their records)."""
    regions = {g: {0: org} for g, org in {**origins_, "cgen_k": 0}.items()}
    for g, runs in block_views(text).items():
        regions.setdefault(g, {}).update(runs)
    regions.update(
        (irmodule.shadow(g, j), element_runs(a))
        for g, parts in (tables or {}).items()
        for j, (a, _) in enumerate(parts)
    )
    recs = records(text)
    for ref, addr in (cells or {}).items():
        g, off = ref if isinstance(ref, tuple) else cell_offset(ref, recs)
        regions.setdefault(g, {})[off] = addr
    return regions


def pointer_tables(tables, psid):
    """``{table: [(addresses, bytes) per part]}`` of the tables of pointers ``tables``
    (``info["ptr_tables"]``: the addresses of each element's low and high bytes) with the
    bytes the PSID loads there."""
    load, _, _, image = sidtrace.psid_parts(psid)
    mem = np.zeros(0x10000, np.uint8)
    mem[load : load + len(image)] = np.frombuffer(image, np.uint8)
    return {
        g: [(a, mem[a].tolist()) for a in parts] for g, parts in (tables or {}).items()
    }


def unfold(h_text):
    """The .h with each constant byte the .c reads by name (``X_K<offset>``, the byte at
    ``X_ORG`` + offset) read from ``cgen_k``, the bytes at their original addresses, so that
    each read is a load from memory."""
    org = suffixed(h_text, "_ORG")
    init, loads = [], {}
    for name in csyntax.integers(h_text):
        region, _, offset = name.rpartition("_K")
        if region in org and offset and csyntax.HEX.issuperset(offset):
            a = (org[region] + int(offset, 16)) & 0xFFFF
            init.append(f"[0x{a:04X}] = {csyntax.defines(h_text)[name]}")
            loads[name] = f" (cgen_k[0x{a:04X}])"
    text = csyntax.redefine(h_text, loads)
    if not init:
        return text
    head, end, tail = text.rpartition("#endif")
    decl = f"static unsigned char cgen_k[0x10000] = {{{', '.join(init)}}};\n"
    return head + decl + end + tail


def visible_bytes(text):
    """Make named scalar bytes observable at -O0 without shifting source locations."""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        extern = "extern " if line.startswith("extern ") else ""
        declared = line.removeprefix(extern + "const uint8_t ")
        name = declared.replace("=", ";").partition(";")
        if declared != line and name[1] and name[0].rstrip().isidentifier():
            lines[i] = extern + " " * len("const") + line[len(extern + "const") :]
    return "\n".join(lines)


def unfolded(c_path, out, *, view=None):
    """Lower one source with named constant reads unfolded for native site tracking."""
    h_text = c_path.with_suffix(".h").read_text(encoding="utf-8")
    c_text = c_path.read_text(encoding="utf-8")
    src = out / "unfolded" / c_path.name
    src.parent.mkdir(exist_ok=True)
    src.write_text(visible_bytes(c_text), encoding="utf-8")
    src.with_suffix(".h").write_text(
        visible_bytes(unfold(h_text if view is None else view(h_text))),
        encoding="utf-8",
    )
    text = irmodule.lower(src, [c_path.parent, DRIVER], ["CGEN_HOST"], passes=True)
    return text, h_text, c_text


class Player:  # pylint: disable=too-few-public-methods
    """The generated C built natively with its song data read sites instrumented; ``cells``
    maps (global, byte offset) pairs or legacy lvalues to their original addresses,
    ``tables`` its tables of pointers to the bytes each element is (:func:`pointer_tables`).
    """

    def __init__(
        self,
        c_path,
        out_dir,
        song,
        copies=(),
        cells=None,
        tables=None,
        *,
        outputs=None,
        driver=False,
        memory=None,
    ):  # pylint: disable=too-many-arguments,too-many-positional-arguments
        c_path = pathlib.Path(c_path).resolve()
        out = pathlib.Path(out_dir).resolve()
        text, h_text, c_text = unfolded(c_path, out)
        helpers = irmodule.read_helpers(text)
        self.origins = origins(h_text)
        self.origins.update((name, lo) for name, (lo, _) in (memory or {}).items())
        text, self.sites = irmodule.instrument(
            text,
            regions_of(self.origins, h_text + c_text, cells, tables),
            irflow.classify(text),
            helpers,
            set(copies),
            {g: [b for _, b in parts] for g, parts in (tables or {}).items()},
            outputs=outputs,
        )
        obj, lib = out / "eventlog.o", out / "eventlog.so"
        irmodule.compile_object(text, obj)
        cc = os.environ.get("HOSTCC", "cc")
        subprocess.run(
            [
                cc,
                *(["-DCGEN_DRIVER"] if driver else []),
                "-O1",
                "-fPIC",
                "-shared",
                "-o",
                lib,
                HARNESS,
                obj,
            ],
            check=True,
        )
        self.lib = ctypes.CDLL(str(lib))
        self.lib.step.argtypes = [ctypes.c_int, ctypes.c_uint8]
        self._arr("u1", 0x10000, "song")[:] = song

    def _arr(self, dtype, n, name):
        ctype = np.ctypeslib.as_ctypes_type(np.dtype(dtype))
        return np.ctypeslib.as_array((ctype * n).in_dll(self.lib, name))

    def run(self, song, frames, io=None):
        """Records (``REC``) of init then `frames` play calls in order, init's reads (its copy
        of the state the original's init left) dropped; ``io`` gives each call's I/O reads
        ``[(address, value)]`` to answer from."""
        ne, nio = (ctypes.c_uint32.in_dll(self.lib, n) for n in ("ne", "nio"))
        cols = [(n, self._arr(t, MAXE, c)) for n, c, t in COLS]
        ioa, iov = self._arr("u2", MAXIO, "ioa"), self._arr("u1", MAXIO, "iov")
        out = []
        for f in tqdm(range(frames + 1), desc="native", unit="frame", mininterval=2):
            reads = np.array((io or {}).get(f, []), int).reshape(-1, 2)
            nio.value = len(reads)
            ioa[: len(reads)], iov[: len(reads)] = reads.T
            k = self.lib.step(int(f == 0), song if f == 0 else 0)
            assert k < 0, f"call {f}: trap {k}"
            if ne.value >= MAXE:
                raise OverflowError(f"call {f}: event log full")
            rec = np.zeros(ne.value, REC)
            rec["frame"] = f
            for n, col in cols:
                rec[n] = col[: ne.value]
            out.append(rec[rec["kind"] != READ] if f == 0 else rec)
        return np.concatenate(out)


def _observe(mpu, log, on_read, reads, *, on_write=None, writes=()):
    """Route the reads of ``reads`` to ``on_read`` and the writes of ``writes`` to
    ``on_write`` while the SID write ``log`` keeps its writes: the machine has one data
    access observer."""

    def write(addr, value):
        if on_write and addr in writes:
            on_write(addr, value)
        if addr in log.registers:
            log._write(addr, value)  # pylint: disable=protected-access

    regs = set(log.registers) | set(writes)
    observe_data_access(mpu, on_read, write, reads=reads, writes=regs)


def _reads(calls, addrs, values=None):
    """``READS`` of the reads ``(call, address[, value])``, one per call and address, sorted."""
    key = np.frombuffer(calls, np.uint32).astype(np.uint64) << 16 | np.frombuffer(
        addrs, np.uint16
    )
    key, first = np.unique(key, return_index=True)
    out = np.zeros(len(key), READS)
    out["frame"], out["addr"] = key >> 16, key & 0xFFFF
    if values is not None:
        out["value"] = np.frombuffer(values, np.uint8)[first]
    return out


def reference(psid, frames, song, loaded, overruns=()):
    """``(writes, io, reads, mask)`` of the original over init and `frames` play calls under
    the translation's overrun rule of the sites ``overruns`` (:func:`sidtrace.overrun_remap`):
    SID writes per call, I/O reads ``{call: [(address, value)]}``, the play calls' ``READS`` of
    song data ``mask``, the bytes of ``loaded`` it never writes."""
    io, written = {}, np.zeros(0x10000, bool)
    calls, addrs, values = array.array("I"), array.array("H"), array.array("B")
    watched = set(np.flatnonzero(loaded).tolist())

    def observe(mpu, mem, log):
        def on_read(a):
            call = len(log.calls) - 1
            if a in IO:
                io.setdefault(call, []).append((a, mem[a]))
            elif call:
                calls.append(call)
                addrs.append(a)
                values.append(mem[a])

        def on_write(a, _):
            written[a] = True

        _observe(
            mpu, log, on_read, set(IO) | watched, on_write=on_write, writes=watched
        )

    writes = sidtrace.trace_psid(
        psid,
        frames,
        song=song,
        observe=observe,
        remap=sidtrace.overrun_remap(overruns),
    )
    mask = loaded & ~written
    reads = _reads(calls, addrs, values)
    return writes, io, reads[mask[reads["addr"]]], mask


def prg_reads(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    prg, frames, song, spans, mask, max_cycles=sidtrace.MAX_CYCLES, *, sid_model="6581"
):
    """``(writes, reads)``: a C64 build's SID writes per call on `sid_model` and the ``READS``
    (values 0) of its play calls' reads of song data; ``spans`` maps its symbols to the
    original addresses of the bytes they hold."""
    calls, addrs = array.array("I"), array.array("H")

    def observe(mpu, syms, log):
        where = {
            syms[s] + i: a
            for s, held in spans.items()
            for i, a in enumerate(held)
            if mask[a]
        }

        def on_read(a):
            if len(log.calls) > 1:
                calls.append(len(log.calls) - 1)
                addrs.append(where[a])

        _observe(mpu, log, on_read, set(where))

    writes = sidtrace.trace_prg(
        prg, frames, song, sid_model=sid_model, observe=observe, max_cycles=max_cycles
    )
    return writes, _reads(calls, addrs)


def keys(reads, value=True):
    """Per ``READS`` row one integer: its call, address and (with ``value``) value."""
    k = reads["frame"].astype(np.uint64) << 16 | reads["addr"]
    return k << 8 | reads["value"] if value else k


def flat(writes):
    """``(frame, register, value)`` rows of SID writes per call."""
    n = np.fromiter(map(len, writes), np.int64, len(writes))
    out = np.zeros((int(n.sum()), 3), np.int64)
    out[:, 0] = np.repeat(np.arange(len(writes)), n)
    out[:, 1:] = np.array([w for ws in writes for w in ws], np.int64).reshape(-1, 2)
    return out


def same_values(reg, val):
    """Per write, whether it leaves its register's value unchanged (a buffer refresh)."""
    reg, val = np.asarray(reg, int), np.asarray(val, int)
    out = np.zeros(len(reg), bool)
    for r in np.unique(reg):
        idx = np.flatnonzero(reg == r)
        out[idx[1:]] = val[idx[1:]] == val[idx[:-1]]
    return out


class Log:
    """A run's records (``REC``) as song data reads, each with the state cell stores and SID
    writes up to the next; entry 0 holds those before the first read."""

    def __init__(self, rec, sites, origins_):
        self.rec, self.sites = rec, sites
        read = rec["kind"] == READ
        self.at = np.flatnonzero(read)
        self.reads = rec[self.at]
        sid = rec["kind"] == SIDW
        self.same = rec["value"] == rec["old"]
        self.same[sid] = same_values(rec["addr"][sid], rec["value"][sid])
        self.spans = sorted(
            (
                (org, name)
                for name, org in origins_.items()
                if name.startswith(("C", "memory_", "data_"))
            ),
            key=lambda s: (s[0], s[1] != "CODE"),
        )
        self.kinds = np.array([k for *_, k in sites] or [""])[self.reads["site"]]

    def __len__(self):
        return len(self.at) + 1

    def __iter__(self):
        return (self[g] for g in range(len(self)))

    def __getitem__(self, g):
        """Entry ``g`` as a record of its read's site, address, value and copy, ``cells``
        and ``sid`` ``[frame, address, value, same]`` with frames from the read's call.
        """
        ev = self._read(self.rec[self.at[g - 1]]) if g else {"frame": 0, "site": None}
        lo = self.at[g - 1] + 1 if g else 0
        hi = self.at[g] if g < len(self.at) else len(self.rec)
        sel = self.rec[lo:hi]
        rows = np.stack(
            [sel["frame"] - ev["frame"], sel["addr"], sel["value"], self.same[lo:hi]], 1
        )
        ev["cells"] = rows[sel["kind"] == CELL].tolist()
        ev["sid"] = rows[sel["kind"] == SIDW].tolist()
        return ev

    def _read(self, r):
        org, name = self.spans[
            np.searchsorted([o for o, _ in self.spans], r["addr"], "right") - 1
        ]
        fn, line, col, kind = self.sites[r["site"]]
        return {
            "frame": int(r["frame"]),
            "site": int(r["site"]),
            "kind": kind,
            "function": fn,
            "line": line,
            "column": col,
            "region": name,
            "offset": int(r["addr"]) - org,
            "addr": int(r["addr"]),
            "value": int(r["value"]),
            "copy": int(r["copy"]) - 1 if r["copy"] else None,
        }

    def sid(self):
        """``(frame, register, value)`` rows of the SID writes in order."""
        w = self.rec[self.rec["kind"] == SIDW]
        return np.stack([w["frame"], w["addr"], w["value"]], 1).astype(np.int64)

    def read_set(self):
        """The ``READS`` of the logged reads, one per call and address."""
        key, first = np.unique(keys(self.reads, False), return_index=True)
        out = np.zeros(len(key), READS)
        out["frame"], out["addr"] = key >> 16, key & 0xFFFF
        out["value"] = self.reads["value"][first]
        return out

    def stored(self, cells):
        """Per read, whether a state cell store up to the next read writes its value to an
        address ``cells`` marks."""
        c = (self.rec["kind"] == CELL) & cells[self.rec["addr"]]
        group = np.cumsum(self.rec["kind"] == READ)
        done = group[c].astype(np.int64) << 8 | self.rec["value"][c]
        want = np.arange(1, len(self.at) + 1, dtype=np.int64) << 8 | self.reads["value"]
        return np.isin(want, done)


def run_tune(psid, frames, song=None, *, lifted=None):
    """``(log, summary, reads, mask)`` of a PSID over init and `frames` play calls,
    translated with the C64 driver or supplied as a gen.h result in ``lifted``.
    The ``reads`` and song data ``mask`` are
    :func:`reference`'s under the translation's overrun rule, of the loaded bytes of no
    instruction the lift translates."""
    from sidlifter import transliterate  # pylint: disable=import-outside-toplevel

    song = sidtrace.default_song(psid) if song is None else song
    with tempfile.TemporaryDirectory() as tmp:
        if not lifted:
            c, _, info = transliterate.transliterate(
                psid, "gen.h", song=song, preserve_loads=True
            )
            lifted = c, info["headers"][song], info
        c, h, info = lifted
        c_path = pathlib.Path(tmp) / "gen.c"
        c_path.write_text(c, encoding="utf-8")
        c_path.with_suffix(".h").write_text(h, encoding="utf-8")
        ref, io, orig, mask = reference(
            psid,
            frames,
            song,
            song_mask(psid, info["starts"]),
            info.get("overruns", ()),
        )
        copies = [f for f, v in info["provenance"]["functions"].items() if v["index"]]
        player = Player(
            c_path,
            tmp,
            mask,
            copies,
            promoted_cells(info, song),
            tables=pointer_tables(info.get("ptr_tables"), psid),
            driver="memory" in info,
            memory=info.get("memory"),
        )
        rec = player.run(song, frames, io)
    log = Log(rec, player.sites, player.origins)
    assert np.array_equal(
        log.sid(), flat(ref)
    ), "native writes differ from the reference"
    kinds = np.bincount(rec["kind"], minlength=3)
    summary = {
        "frames": frames + 1,
        "reads": int(kinds[READ]),
        "cell_writes": int(kinds[CELL]),
        "sid_writes": int(kinds[SIDW]),
        "song_bytes": int(mask.sum()),
        "code_cells": info["provenance"].get("cells"),
        "sites": [list(s) for s in player.sites],
    }
    return log, summary, orig, mask


def main(argv=None):
    """CLI: write OUT/events.jsonl and OUT/summary.json for a PSID."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("psid")
    ap.add_argument("out", help="output directory")
    ap.add_argument("--song", type=int, help="0-based subtune (default: start song)")
    end = ap.add_mutually_exclusive_group(required=True)
    end.add_argument("--frames", type=int)
    end.add_argument(
        "--hvsc", help="HVSC root (DOCUMENTS/Songlengths.md5): song length"
    )
    args = ap.parse_args(argv)
    psid = pathlib.Path(args.psid).read_bytes()
    song = sidtrace.default_song(psid) if args.song is None else args.song
    frames = args.frames or sidtrace.song_calls(psid, song, args.hvsc)
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    evs, s, _, _ = run_tune(psid, frames, song)
    with open(out / "events.jsonl", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r, separators=(",", ":")) + "\n" for r in evs)
    (out / "summary.json").write_text(json.dumps(s), encoding="utf-8")
    print(
        f"{s['reads']} song data reads at {len(s['sites'])} sites, "
        f"{s['cell_writes']} cell writes, {s['sid_writes']} SID writes"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
