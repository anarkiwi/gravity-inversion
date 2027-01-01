"""Join generated reads to Jennings Handler's certified song memory evidence."""

from bisect import bisect_right
from collections import defaultdict
import json

from jennings_handler import memory

from tree_sitter import Query, QueryCursor

from sidlifter import (
    costs,
    csyntax,
    emitmetrics,
)

_READ = Query(
    csyntax.C,
    """(call_expression function:(identifier) @name) @call
(subscript_expression argument:[(identifier) (field_expression)] @name) @array""",
)


def sidecar(path):
    """Memory evidence beside a corpus lift or a named readability fixture."""
    return path.with_suffix(".memory.json")


def save(path, layout):
    """Reuse the layout passed to synthesis, before adding synthetic witnesses."""
    dest = sidecar(path)
    if layout is None:
        dest.unlink(missing_ok=True)
    else:
        dest.write_text(json.dumps(memory.evidence(layout)), encoding="utf-8")


def describe(site):
    """Static uses of a read. A sink PC witnesses value flow, not temporal pairing."""
    parts = [f'load ${site["pc"]:04X}']
    if ext := site.get("extent"):
        parts.append(f'base ${ext["base"]:04X} stride {ext["stride"]}')
    for sink in site["sinks"]:
        parts.append(f'{sink["tag"]} at ${sink["pc"]:04X}')
        for pair in sink.get("shared_index", ()):
            parts.append(
                f'${pair["address"]:04X} shares index with voice {pair["voice"]}'
            )
    return ", ".join(parts)


def links(report, pcs):
    """Read-site links for exact emitter PCs."""
    return [
        {"link": "memory-read", "text": describe(site), "site": site}
        for site in report.get("sites", ())
        if not site["store"] and "bank" not in site and site["pc"] in pcs
    ]


def at_address(report, address):
    """Witnesses touching a byte, independent of any C expression."""
    result = links(
        report,
        {
            s["pc"]
            for s in report.get("sites", ())
            if address in s["addresses"] and not s["store"]
        },
    )
    if address in (report.get("scratch") or ()):
        result.append({"link": "scratch", "text": "dead at play entry"})
    for patch in report.get("patches", ()):
        if patch["address"] == address:
            result.append(
                {
                    "link": "patch",
                    **patch,
                    "text": f'written instruction byte at ${patch["pc"]:04X} + {patch["offset"]}',
                }
            )
    return result


def _role(site, splits):
    if any(s.get("shared_index") for s in site["sinks"]):
        return "shared-voice-index"
    if ext := site.get("extent"):
        if ext["base"] in splits:
            return "split-table"
        if ext["stride"] > 1:
            return "record-stride"
    if site["sinks"]:
        return "value-flow"
    return None


def _index(report):
    """Group candidate readers by instruction and address."""
    splits = {v[k] for v in report["splits"] for k in ("low", "high")}
    readers, cells = {}, defaultdict(list)
    for site in report["sites"]:
        if site["store"] or "bank" in site:
            continue
        if role := _role(site, splits):
            readers[site["pc"]] = role, describe(site)
            for address in site["addresses"]:
                cells[address].append(site["pc"])
    return readers, cells


def _matches(readers, pcs):
    groups = defaultdict(list)
    for pc in pcs:
        if pc in readers:
            groups[readers[pc][0]].append(pc)
    return groups.items()


def findings(unit, loads, path, info=None):
    """Exact table-read matches and address-only matches for constant region reads."""
    if not sidecar(path).is_file():
        return
    report = json.loads(sidecar(path).read_text(encoding="utf-8"))
    readers, cells = _index(report)
    for key, pc in mapped_reads(unit.text, info or {}, report):
        loads.setdefault(key, ([pc], key[:2]))
    for name, node, line, position, pcs, address, match in _matched_reads(
        unit, loads, cells
    ):
        for role, group in _matches(readers, pcs):
            reason = f"{match}/{role}"
            yield {
                "kind": "semantic-read",
                "shape": reason,
                "reason": reason,
                "operations": 1,
                "line": line,
                "function": name,
                "detail": unit.src(node),
                "evidence": ". ".join(readers[pc][1] for pc in group),
                "readers": group,
                "bases": [address] if match == "address" else [],
                "position": list(position) if match == "load" else None,
            }


def _matched_reads(unit, loads, cells):
    starts = csyntax.line_starts(unit.text)
    for name in unit.fns:
        if name == "cgen_init":
            continue
        for node, _ in costs.walk(unit.body(name)):
            if node.get("kind") == "CallExpr":
                array = costs.callee(node)
            elif node.get("kind") == "ArraySubscriptExpr" and unit.rvalue(node):
                array = unit.src(node["inner"][0]).strip("() ")
            else:
                continue
            offset = unit.span(node)[0]
            line = bisect_right(starts, offset)
            column = offset - starts[line - 1] + 1
            pcs, position = loads.get((line, column, array), (None, None))
            address = (
                unit.address(node) if node["kind"] == "ArraySubscriptExpr" else None
            )
            if pcs:
                yield name, node, line, position, pcs, address, "load"
            elif array in unit.arrays and address in cells:
                yield name, node, line, position, cells[address], address, "address"


def mapped_reads(code, info, report):
    """Match one emitted read to a unique instruction and its certified region."""
    regions = info.get("memory", {})
    if not regions or not report:
        return
    mapping = info.get("source_maps", {})
    origins = emitmetrics.origins(mapping.get("None", mapping.get(None, {})))
    sites = {
        s["pc"]: s["addresses"]
        for s in report["sites"]
        if not s["store"] and "bank" not in s
    }
    candidates = defaultdict(list)
    for name, region, (line, column) in _references(code, info):
        pcs = {
            pc
            for pc in origins.get(line + 1, ())
            if sites.get(pc)
            and all(emitmetrics.contains(info, region, addr) for addr in sites[pc])
        }
        if len(pcs) == 1:
            candidates[line + 1, pcs.pop()].append((column + 1, name))
    for (line, pc), refs in candidates.items():
        if len(refs) == 1:
            col, name = refs[0]
            yield (line, col, name), pc


def _references(code, info):
    regions = info["memory"]
    members = set(info.get("state", {}).get("members", ()))
    for _, nodes in QueryCursor(_READ).matches(
        csyntax.PARSER.parse(code.encode()).root_node
    ):
        node = nodes["name"][0]
        name = csyntax.text(node)
        call = "call" in nodes
        region = name.removeprefix("read_").removesuffix("_at") if call else name
        if node.type == "field_expression":
            region = name.removeprefix("mlir_state.")
            if region not in members:
                continue
        if region not in regions or (call and name != f"read_{region}_at"):
            continue
        expr = nodes["call" if call else "array"][0]
        if (
            expr.parent.type == "assignment_expression"
            and csyntax.field(expr.parent, "left") == expr
        ):
            continue
        yield name, region, node.start_point
