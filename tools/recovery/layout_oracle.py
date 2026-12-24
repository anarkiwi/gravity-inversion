"""Score inferred layout facts against frozen independent labels."""

from itertools import combinations
import json
from pathlib import Path

EXPECTED = Path("out") / "layout-study" / "expected.json"


def load(path=EXPECTED):
    """Return the frozen labels by case hash."""
    return json.loads(path.read_bytes())


def comparison(expected, actual, unlabelled=()):
    """Null precision or recall indicates no corresponding denominator."""
    hits = len(actual & expected)
    return {
        "tp": hits,
        "fp": len(actual - expected),
        "fn": len(expected - actual),
        "precision": hits / len(actual) if actual else None,
        "recall": hits / len(expected) if expected else None,
        "missing": sorted(expected - actual),
        "extra": sorted(actual - expected),
        "unlabelled": sorted(unlabelled),
    }


def inventory(targets, observations, known):
    """Do not count predictions outside the labelled universe as errors."""
    expected = set(targets)
    found = set(observations)
    judged = found & (expected | set(known))
    return comparison(expected, judged, found - judged)


def edges(groups):
    """A group of k fields asserts k choose two unordered links."""
    return {pair for group in groups for pair in combinations(sorted(set(group)), 2)}


def memberships(groups, observed):
    """Check co-membership and whole groups on labelled, nonsingleton fields."""
    expected = {tuple(sorted(g)) for g in groups if len(g) > 1}
    known = {s for g in expected for s in g}
    projected = {tuple(sorted(set(g) & known)) for g in observed}
    predicted = {g for g in projected if len(g) > 1}
    result = comparison(edges(expected), edges(predicted))
    result["exact"] = comparison(expected, predicted)
    result["unlabelled"] = sorted({s for g in observed for s in g if s not in known})
    return result


def declarations(expected, actual):
    """One unit per storage object. A mismatched object is missing and spurious."""
    matches = set(expected).intersection(actual)
    errors = {}
    for name in sorted(matches):
        wrong = {
            k: [v, actual[name].get(k)]
            for k, v in expected[name].items()
            if v is not None and actual[name].get(k) != v
        }
        if wrong:
            errors[name] = wrong
    correct = matches - errors.keys()
    result = comparison(set(expected), correct, actual.keys() - expected.keys())
    result["fp"] = len(errors)
    result["extra"] = sorted(errors)
    result["precision"] = len(correct) / len(matches) if matches else None
    result["mismatch"] = errors
    return result


def ordered_pairs(expected, actual):
    """Judge orientation and partner for any predicted address component."""
    words = {tuple(p) for p in expected}
    known = {s for pair in words for s in pair}
    found = {tuple(p) for p in actual}
    judged = {p for p in found if known.intersection(p)}
    return comparison(words, judged, found - judged)


def coverage(targets, observed):
    """Positive labels alone cannot establish precision."""
    result = inventory(targets, observed, targets)
    result["precision"] = None
    return result


def score(expected_case, actual):
    """Score one case without importing or calling any recognizer."""
    labels = expected_case
    declared = labels["types"]
    tables = set(actual.get("tables", {}))
    groups = actual.get("groups", [])
    records = actual.get("records", groups)
    if isinstance(records, dict):
        records = records.values()
    observed = tables | {
        s for collection in (groups, records) for group in collection for s in group
    }
    fields = set(labels["fields"])
    constants = set(labels["constants"])
    folded = {
        k for k, v in actual.get("types", {}).items() if v.get("kind") == "constant"
    }
    return {
        "cursors": inventory(labels["cursors"], actual.get("cursors", {}), declared),
        "tables": inventory(labels["tables"], tables, declared),
        "fields": coverage(fields, observed),
        "data_fields": coverage(fields - constants, observed),
        "constants": coverage(constants, folded),
        "groups": memberships(labels["groups"], groups),
        "records": memberships(labels["records"].values(), records),
        "lanes": memberships(
            labels.get("lane_groups", []), actual.get("lanes", groups)
        ),
        "pairs": ordered_pairs(labels["pairs"], actual.get("pairs", [])),
        "types": declarations(declared, actual.get("types", {})),
    }
