"""PSID profiling, table modes and scorecard replay on synthetic programs."""

import csv
import hashlib
import json
from types import SimpleNamespace

import pytest
from deity_informant import NATIVE
from jennings import dasm
from pypsid import write_psid

from test_runscope import hvsc

from sidlifter import liftime, scorecard

native = pytest.mark.skipif(not NATIVE, reason="needs the native extension")


def _write(path, source, **header):
    program = dasm.assemble(source, origin=0x1000)
    path.write_bytes(
        write_psid(
            load=program.origin,
            init=program.labels["init"],
            play=program.labels["play"],
            image=bytes(program.code),
            **header,
        )
    )
    return program.labels


def _tune(path):
    labels = _write(
        path,
        """
        init: STA $20
        RTS
        play: INC $20
        LDA $20
        AND #3
        TAX
        LDA data,X
        STA $D400
        RTS
        data: .byte 2,4,6,8
        end:
        """,
        songs=2,
        start_song=2,
    )
    return {"tables": [{"start": labels["data"], "end": labels["end"]}]}


def _certificate(folder):
    (facts,) = json.loads((folder / "facts.json").read_text())
    (certificate,) = dict(facts)["certificates"]
    return dict(certificate)


def test_psid_of_parses_a_named_path(tmp_path):
    """The output name defaults to the stem and stays inside its destination."""
    path = tmp_path / "input.sid"
    assert liftime.psid_of(str(path)) == ("input", path)
    assert liftime.psid_of(f"tune={path}") == ("tune", path)
    with pytest.raises(ValueError, match="invalid output name"):
        liftime.psid_of(f"../tune={path}")


def test_same_writes_each_output_and_compares_all_of_them(tmp_path):
    """A change to any individual artifact breaks byte equality."""
    texts = ("int c;", "int h;", "[]", "[]", "[]")
    assert liftime.same(texts, tmp_path, None) is None
    assert [(tmp_path / f).read_text() for f in liftime.OUTPUTS] == list(texts)
    assert liftime.same(texts, None, tmp_path) is True
    for i, _ in enumerate(texts):
        changed = list(texts)
        changed[i] += " "
        assert liftime.same(changed, None, tmp_path) is False


@native
def test_start_song_uses_certified_default_scope(tmp_path):
    """The default scope certifies the header's start song."""
    tune = tmp_path / "input.sid"
    _tune(tune)
    result = tmp_path / "report.json"
    liftime.main([str(tune), "--json", str(result), "--out", str(tmp_path)])
    row = json.loads(result.read_text())["input/detected"]
    assert row["states"]["n"] == row["cost0"]["states"] == 1
    assert row["lift.wholeprog"]["n"] == sum(k.startswith("native") for k in row)
    folder = tmp_path / "input/detected"
    assert _certificate(folder)["form"] == "certificate"
    (folder / "gen.h").write_bytes(
        (folder / "gen.h").read_bytes().replace(b"\n", b"\r\n")
    )
    assert liftime.main([str(tune), "--against", str(tmp_path)]) == 1


@native
def test_batch_profiles_and_compares_in_input_order(tmp_path, capsys):
    """Invalid inputs retain their positions and successful jobs can be compared."""
    tune = tmp_path / "input.sid"
    bad = tmp_path / "bad.sid"
    bad.write_bytes(b"bad")
    oracle = tmp_path / "oracle"
    oracle.mkdir()
    (oracle / "x.json").write_text(json.dumps(_tune(tune)))
    (oracle / "bad.json").write_text('{"tables": []}')
    out = tmp_path / "out"
    profiles = tmp_path / "profiles"
    result = tmp_path / "result.json"
    modes = ("detected", "none", "oracle")
    argv = [
        str(bad),
        f"x={tune}",
        "--jobs",
        "2",
        "--window",
        "2",
        "--modes",
        ",".join(modes),
        "--oracle",
        str(oracle),
        "--calls",
        "4",
        "--json",
        str(result),
    ]
    liftime.main(argv + ["--song", "2", "--out", str(out), "--cprofile", str(profiles)])
    rows = json.loads(result.read_text())
    assert list(rows) == [f"{name}/{mode}" for name in ("bad", "x") for mode in modes]
    for mode in modes:
        assert "sid" in rows[f"bad/{mode}"]["error"].lower()
        row = rows[f"x/{mode}"]
        assert row["states"]["n"] == row["certify"]["n"] == 1
        assert row["cost0"]["states"] == 1 and row["cost0"]["calls"] == 4
        folder = out / "x" / mode
        source = (folder / "gen.c").read_text()
        assert "void play(" in source and "io_write(" in source
        assert "void init(" in (folder / "gen.h").read_text()
        assert _certificate(folder)["calls"] == 4
    assert rows["x/oracle"]["lift.declared"]["n"] > 0
    assert rows["x/detected"]["lift.tables"]["n"] > 0
    assert {p.name for p in profiles.iterdir()} == {
        f"x-{mode}.pstats" for mode in modes
    }
    liftime.main(argv + ["--against", str(out)])
    repeated = json.loads(result.read_text())
    assert all(repeated[f"x/{mode}"]["identical"] for mode in modes)
    output = capsys.readouterr().out
    assert "| phase | x/detected | x/none | x/oracle |" in output
    assert f"identical to {out}: 3/6" in output


@pytest.mark.parametrize(
    "args, option",
    [
        (["--out", "ref", "--against", "./ref"], "--against"),
        (["--modes", "invalid"], "modes"),
        (["--song", "0"], "--song"),
        (["--scope", "length"], "--calls"),
        (["--modes", "detected,oracle"], "--oracle"),
        (["--calls", "0"], "--calls"),
        (["--calls", "-1"], "--calls"),
    ],
)
def test_invalid_options_fail_before_lifting(args, option, capsys):
    """Reject inconsistent options before opening the PSID."""
    with pytest.raises(SystemExit) as error:
        liftime.main(["missing.sid", *args])
    assert error.value.code == 2
    assert option in capsys.readouterr().err.splitlines()[-1]


@native
def test_repeated_destinations_and_sampler_are_serial(tmp_path, monkeypatch, capsys):
    """Repeated destinations serialize both lifts and forward the scope to py-spy."""
    commands = []

    def sample(cmd, **_):
        commands.append(cmd)
        return SimpleNamespace(returncode=2, stderr=b"unavailable")

    def translate(psid, tables, args):
        assert tables is None and args.song is None and args.calls == 9
        return psid.decode(), "", {}

    monkeypatch.setattr(liftime, "translate", translate)
    monkeypatch.setattr(liftime.subprocess, "run", sample)
    (tmp_path / "a").write_bytes(b"first")
    (tmp_path / "b").write_bytes(b"last")
    liftime.main(
        [
            f"song={tmp_path / 'a'}",
            f"song={tmp_path / 'b'}",
            "--workers",
            "2",
            "--pyspy",
            str(tmp_path),
            "--calls",
            "9",
            "--out",
            str(tmp_path),
        ]
    )
    assert (tmp_path / "song/detected/gen.c").read_text() == "last"
    assert len(commands) == 2
    assert all(cmd[-4:] == ["--workers", "1", "--calls", "9"] for cmd in commands)
    messages = capsys.readouterr()
    assert "running lifts serially" in messages.err
    assert "py-spy exited 2: unavailable" in messages.out


@native
def test_score_manifest(tmp_path):
    """Verify a single selected song and reject invalid manifest claims."""
    path = tmp_path / "case.sid"
    _tune(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = tmp_path / "set.csv"
    with manifest.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["path", "sha256", "song", "plays", "player"])
        writer.writerow([path.name, digest, 2, 4, "test"])
    dest = tmp_path / "report"
    command = ["--manifest", str(manifest), "--root", str(tmp_path), "--out", str(dest)]
    assert scorecard.main(command) == 0
    report = json.loads((dest / "summary.json").read_text())
    assert report["states_available"] == 2 and report["states_checked"] == 1
    assert report["metrics"]["checked_calls"]["total"] == 5
    assert report["metrics"]["c_named_io_writes"]["total"] == 1
    row = json.loads((dest / "measurements.jsonl").read_text())
    with pytest.raises(ValueError, match="digest"):
        scorecard.psid(path, dict(row, sha256="bad"))
    with pytest.raises(ValueError, match="valid song"):
        scorecard.psid(path, dict(row, song=3))


def test_batch_failure_and_resummary(tmp_path):
    """Failed rows remain available for a summary without rerunning lifts."""
    manifest = tmp_path / "inputs.csv"
    manifest.write_text(
        "path,sha256,song,plays\nmissing.sid,a,1,2\nmissing.sid,b,1,2\nmissing.sid,c,1,2\n"
    )
    dest = tmp_path / "batch"
    command = ["--manifest", str(manifest), "--root", str(tmp_path), "--out", str(dest)]
    assert scorecard.main([*command, "--workers", "2", "--window", "2"]) == 1
    rows = dest / "measurements.jsonl"
    assert {
        json.loads(line)["sha256"] for line in rows.read_text().splitlines()
    } == set("abc")
    summary = json.loads((dest / "summary.json").read_text())
    assert summary["failure_counts"] == {"FileNotFoundError": 3}
    replay = tmp_path / "summary"
    profile = tmp_path / "profile"
    args = ["--input", str(rows), "--out", str(replay), "--profile-dir", str(profile)]
    assert scorecard.main(args) == 1
    assert not profile.exists()
    assert json.loads((replay / "summary.json").read_text()) == summary
    with pytest.raises(FileExistsError):
        scorecard.main(command)


@native
def test_header_selects_extra_banks(tmp_path):
    """All three SID chips named in a v4 PSID header receive checked writes."""
    path = tmp_path / "banks.sid"
    _write(
        path,
        """
        init: RTS
        play: LDA #1
        STA $D400
        STA $D427
        STA $DE03
        RTS
        """,
        version=4,
        second_sid=0x42,
        third_sid=0xE0,
    )
    row = {
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "song": 1,
        "plays": 4,
    }
    metrics = scorecard.psid(path, row)["metrics"]
    assert metrics["io_writes_checked"] == 12
    assert metrics["c_named_io_writes"] == 3


@native
def test_length_scope_holds_selected_song_only(tmp_path):
    """Resolve the start song from HVSC and fail closed on an undocumented song."""
    path = tmp_path / "case.sid"
    _tune(path)
    report = tmp_path / "report.json"
    root = hvsc(tmp_path, {path.read_bytes(): "0:01 0:02.5"})
    args = [str(path), "--scope", "length", "--hvsc", str(root), "--json", str(report)]
    assert liftime.main(args) == 0
    assert json.loads(report.read_text())["case/detected"]["cost0"]["calls"] == 126
    assert liftime.main([*args, "--song", "1"]) == 0
    assert json.loads(report.read_text())["case/detected"]["cost0"]["calls"] == 51
    hvsc(root, {})
    assert liftime.main(args) == 1
    assert (
        "no documented length for song 2"
        in json.loads(report.read_text())["case/detected"]["error"]
    )
