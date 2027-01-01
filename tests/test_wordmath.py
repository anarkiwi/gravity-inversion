"""Tests for sidlifter/wordmath.py: 16-bit arithmetic left in bytes."""

import json
import tomllib

import pytest

from sidlifter import (
    readability,
    wordmath,
)
from sidlifter.constructs import ROOT

BODY = "void f(uint8_t i, uint8_t c) {{ uint8_t v = a[i]; uint16_t w; {} }}"


@pytest.mark.parametrize(
    "body, found",
    [
        ("w = ((uint16_t)hi[i] << 8) | lo[i];", {"join": 1}),
        ("w = lo[i] + (hi[i] << 8);", {"join": 1}),
        ("w = word(acc0, i); word_set(acc0, i, w + 1);", {}),
        ("w = (v << 4) | c; v = w >> 4;", {}),
        ("hi[i] = (uint8_t)(w >> 0x8);", {"split": 1}),
        ("hi[i] = hi[i] + b + (v < b);", {"carry": 1}),
        ("hi[i] -= (uint8_t)!(v >= b);", {"carry": 1}),
        ("uint8_t k = v < b; hi[i] = hi[i] + k;", {"carry": 1}),
        ("uint8_t k; if (v) k = 0; else k = v < b; hi[i] = k + v;", {"carry": 1}),
        ("uint8_t k = 1; if (v) k = 0; v = v + k;", {}),
        ("uint8_t k = v < b; k++; v = v + k;", {}),
        ("uint8_t k = v < b; k += 2; v = v + k;", {}),
        ("c = v < b; v = v + c;", {}),
        ("if (v < b) v = v + b;", {}),
    ],
)
def test_count(body, found):
    """Each byte operation of a word counts where it is one, whatever the variable is called."""
    want = dict.fromkeys(wordmath.CLASSES, 0) | found
    assert wordmath.count(BODY.format(body)) == want


def test_metric_covers_the_generated_c(tmp_path, capsys):
    """The metric gives every class of every generated file; without any it fails."""
    assert wordmath.main(["--out", str(tmp_path)]) == 1
    readability.main(["fuzz-loop-0", "--out", str(tmp_path), "--no-reading"])
    capsys.readouterr()
    assert wordmath.main(["--out", str(tmp_path)]) == 0
    got = json.loads(capsys.readouterr().out)
    assert set(got) == {f"fuzz-loop-0:{name}" for name in wordmath.CLASSES}


def test_every_ratcheted_file_has_a_budget():
    """The metric's budget holds the files the readability budget does."""
    cfg = tomllib.loads((ROOT / "virtuous-cycles.toml").read_text(encoding="utf-8"))
    paths = {m["name"]: ROOT / m["budget"] for m in cfg["metric"]}
    stems = [
        {key.split(":")[0] for key in json.loads(paths[name].read_bytes())["budgets"]}
        for name in ("readability", "wordmath")
    ]
    assert stems[0] == stems[1]
