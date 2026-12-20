"""Tests for tools/ask.py and tools/reprocheck.py on test_reduce's synthetic sequencer, and on
stand-in synth results for the questions that read what the installed awhbitahl lacks.
"""

import json
import pickle
import sys
from types import SimpleNamespace

import pytest
from awhbitahl import runfacts, synth

import ask
import reprocheck
from test_reduce import player

#: Opcodes of the stand-in image: ``LDA (zp),Y``, ``BNE``, ``JSR`` and ``LDA`` absolute.
INDY, BNE, JSR, LDA = 0xB1, 0xD0, 0x20, 0xAD


@pytest.fixture(scope="module", name="tune")
def fixture_tune():
    """(PSID, symbols, stack) of the synthetic player with two songs."""
    psid, syms = player()
    return psid, syms, ask.Stack(psid)


def status(stack, question):
    """The status and line of `question` asked of `stack`."""
    return ask.answer(stack, question)[:2]


def test_open_answers_by_the_calls_named(tune):
    """A short cap leaves the orbit open, a long one closes it."""
    _, _, stack = tune
    assert ask.answer(stack, "open:10") == (
        ask.YES,
        "yes open:10: 22 calls over 2 states",
        22,
    )
    assert status(stack, "open:4096")[0] == ask.NO


def test_certificate_questions_read_the_records(tune):
    """Counts, routes and refusal come from the certified facts."""
    _, _, stack = tune
    most = max(c["calls"] for c in stack.song.certificates)
    assert ask.answer(stack, f"count:calls>={most}")[::2] == (ask.YES, most)
    assert status(stack, f"count:calls>={most + 1}")[0] == ask.NO
    assert status(stack, "count:nope>=1")[0] == ask.UNASKED
    route = next(iter(stack.song.proven.values()))
    assert status(stack, f"form:{route}")[0] == ask.YES
    assert status(stack, "form:nothing")[0] == ask.NO
    assert status(stack, "refused") == (ask.NO, "no refused: certified")


def test_fact_questions_tell_song_from_synthetic(tune):
    """Executed instructions and accesses, by origin."""
    _, syms, stack = tune
    assert status(stack, f"fact:executed:{syms['play']}")[0] == ask.YES
    assert status(stack, f"fact:executed:0x{syms['dead']:04X}")[0] == ask.NO
    assert status(stack, f"fact:load:{syms['fetch']}:{syms['seq']}@song")[0] == ask.YES
    assert status(stack, f"fact:load:{syms['fetch']}:{syms['dur']}@song")[0] == ask.NO
    assert status(stack, f"fact:store:{syms['tempo'] + 2}@synthetic")[0] == ask.NO
    assert status(stack, f"fact:store:{syms['tempo'] + 2}")[0] == ask.YES


def test_side_and_stray_read_run_synth_as_the_lift_does(tune):
    """The lift stops at synth, whose sides and facts the questions read."""
    _, _, stack = tune
    got = stack.synthesized[0]
    side = got.sides[0]
    name = f"side:0x{side.branch:X}-0x{side.target:X}"
    assert status(stack, f"{name}={side.outcome}")[0] == ask.YES
    assert status(stack, f"{name}=other")[0] == ask.NO
    assert status(stack, "side:1-2=closed")[0] == ask.UNASKED
    assert status(stack, "stray-read")[0] == ask.NO
    assert status(stack, "stray-read:bogus")[0] == ask.UNASKED


def test_a_question_the_tune_or_stack_cannot_answer_is_unasked(tune):
    """Unknown questions, a refused certification and a tune that does not run exit 2."""
    psid, syms, stack = tune
    assert status(stack, "nonsense")[0] == ask.UNASKED
    assert status(stack, "Open")[0] == ask.UNASKED
    refused = SimpleNamespace(facts=runfacts.Unproven("no cover point"))
    assert ask.ask_refused(refused, ask.Asked("refused", ("cover",)))[0]
    assert not ask.ask_refused(refused, ask.Asked("refused", ("input",)))[0]
    held = ask.Stack(psid)
    held.__dict__["facts"] = runfacts.Unproven("no cover point")
    assert status(held, "count:calls>=1") == (
        ask.UNASKED,
        "unasked count:calls>=1: refused: no cover point",
    )
    stuck = bytearray(psid)
    for name in ("seq", "s3"):
        stuck[len(psid) - (0x1000 + len(psid) - 126 - syms[name])] = 0xFF
    assert status(ask.Stack(bytes(stuck)), "open:100")[0] == ask.UNASKED
    assert status(ask.Stack(b"junk"), "open")[0] == ask.UNASKED


def synthetic(**kw):
    """A stand-in stack: an image of one ``(zp),Y`` load at 0x10 and branches at 0x20 and
    0x30, song facts, and synth's result from `kw`."""
    image = bytearray(0x100)
    image[0x10:0x12] = [INDY, 0x02]
    image[0x20:0x22] = image[0x30:0x32] = [BNE, 0x04]
    song = SimpleNamespace(
        accesses={(0x10, False): frozenset({0x80})},
        bases={(0x10, False, 0): {(0x8E, 0)}},
    )
    got = SimpleNamespace(
        facts=SimpleNamespace(bases=kw.get("bases", {})),
        runs=kw.get("runs", ()),
        sides=kw.get("sides", ()),
    )
    return SimpleNamespace(
        states=[SimpleNamespace(memory=bytes(image))],
        song=song,
        synthesized=(got, {}, kw.get("closings", [])),
        domain=SimpleNamespace(reach={("indy", 0x02): frozenset({0x80, 0x90})}),
        info=kw.get("info", {}),
    )


def test_stray_read_levels_differ_in_what_they_hold_a_read_against():
    """The reach of the pointer, its base against it, and the site's own reads."""
    stack = synthetic(
        bases={(0x10, False, 0): {(0x8E, 2)}, (0x10, True, 1): {(0x70, 0)}}
    )
    assert ask.ask_stray_read(stack, ask.Asked("stray-read"))[0] is False
    assert ask.ask_stray_read(stack, ask.Asked("stray-read", ("reach",)))[0] is False
    past = synthetic(bases={(0x10, False, 0): {(0x8E, 9)}})
    assert ask.ask_stray_read(past, ask.Asked("stray-read"))[0] is False
    assert ask.ask_stray_read(past, ask.Asked("stray-read", ("reach",)))[0] is True
    advanced = synthetic(bases={(0x10, False, 0): {(0x90, 0)}})
    assert ask.ask_stray_read(advanced, ask.Asked("stray-read"))[0] is False
    elsewhere = synthetic(bases={(0x10, False, 0): {(0x70, 0)}})
    yes, found, _ = ask.ask_stray_read(elsewhere, ask.Asked("stray-read"))
    assert yes and "$0010 reads $0070" in found
    yes, found, n = ask.ask_stray_read(stack, ask.Asked("stray-read", ("site",)))
    assert (yes, n) == (True, 0) and "$0010 reads $0090" in found
    assert ask.ask_stray_read(stack, ask.Asked("stray-read", ("base",)))[0] is True
    assert (
        ask.ask_stray_read(stack, ask.Asked("stray-read", ("site", "0x11")))[0] is False
    )


def test_varied_unproven_needs_a_changed_byte_only_unproven_stores_write(monkeypatch):
    """A run changing a byte the unproven stores write, narrowed by address."""
    run = SimpleNamespace(changed=((0x50, 0xFF, 1), (0x10000, 1, 1)))
    stack = synthetic(runs=(run,))
    monkeypatch.setattr(
        ask, "stack_has", lambda *_: lambda song, got: {0x40: {0x50, 0x51}}
    )
    assert ask.ask_varied_unproven(stack, ask.Asked("varied-unproven"))[::2] == (
        True,
        0,
    )
    assert (
        ask.ask_varied_unproven(stack, ask.Asked("varied-unproven", ("0x51",)))[0]
        is False
    )
    monkeypatch.setattr(ask, "stack_has", lambda *_: lambda song, got: {0x40: {0x51}})
    assert ask.ask_varied_unproven(stack, ask.Asked("varied-unproven"))[0] is False


def a_side(branch, target, outcome):
    """A stand-in side of synth's result."""
    return SimpleNamespace(branch=branch, target=target, outcome=outcome)


def copies(monkeypatch, image_at, sides, closed):
    """A stand-in stack with `image_at` written into its image, `sides` and a closing of
    `closed`, whose ``copy_of`` matches any branch at 0x30 or above; the sides asked."""
    asked = []

    def copy_of(_image, _closing, at):
        asked.append(at)
        return ({}, range(0x1F, 0x22), at[0] - 0x20) if at[0] >= 0x30 else None

    monkeypatch.setattr(ask, "stack_has", lambda *_: copy_of)
    path = (0x1C, 0x1F, closed[0])
    stack = synthetic(sides=sides, closings=[SimpleNamespace(side=closed, path=path)])
    image = bytearray(stack.states[0].memory)
    for at, data in image_at.items():
        image[at : at + len(data)] = data
    stack.states[0].memory = bytes(image)
    return stack, asked


def test_copy_asymmetry_pairs_a_branch_side_the_same_displacement_on(monkeypatch):
    """Of two relative branches only the side as far on as the closed one is its copy's."""
    sides = (
        a_side(0x20, 0x26, "closed"),
        a_side(0x30, 0x36, "open"),
        a_side(0x30, 0x32, "unreachable"),
        a_side(0x38, 0x3E, "closed"),
    )
    stack, asked = copies(monkeypatch, {}, sides, (0x20, 0x26))
    yes, found, n = ask.ask_copy_asymmetry(stack, ask.Asked("copy-asymmetry"))
    assert (yes, n) == (True, 4)
    assert (
        found
        == "$0020-$0026 closed, $0030-$0036 open (copy of 2 instructions from $001F)"
    )
    assert asked == [(0x30, 0x36)]
    for named, yes in (("0x38", False), ("0x20", False), ("0x20,0x30-0x36", True)):
        q = ask.Asked("copy-asymmetry", (named,))
        assert ask.ask_copy_asymmetry(stack, q)[0] is yes
    q = ask.Asked("copy-asymmetry", ("0x20,0x30-0x32",))
    assert not ask.ask_copy_asymmetry(stack, q)[0]


def test_copy_asymmetry_takes_an_unreachable_copy_as_proven(monkeypatch):
    """A copy's corresponding side proven unreachable is no asymmetry; unread is one."""
    sides = (a_side(0x20, 0x26, "closed"), a_side(0x30, 0x36, "unreachable"))
    stack, _ = copies(monkeypatch, {}, sides, (0x20, 0x26))
    assert ask.ask_copy_asymmetry(stack, ask.Asked("copy-asymmetry"))[:2] == (
        False,
        "none",
    )
    stack.synthesized[0].sides = (sides[0], a_side(0x30, 0x36, "unread"))
    assert ask.ask_copy_asymmetry(stack, ask.Asked("copy-asymmetry"))[0] is True


def test_copy_asymmetry_pairs_a_computed_transfer_to_the_same_target(monkeypatch):
    """Of two ``JSR`` with a patched operand the copy's side is the one to the closed side's
    target, asked of ``copy_of`` at the closed side's displacement; another target is no
    copy of it, however far on it is."""
    jsr = {0x20: [JSR, 0, 0x08], 0x30: [JSR, 0, 0x08], 0x38: [LDA, 0, 0x08]}
    sides = (
        a_side(0x20, 0x809, "closed"),
        a_side(0x30, 0x84B, "unread"),
        a_side(0x30, 0x819, "open"),
        a_side(0x38, 0x809, "open"),
    )
    stack, asked = copies(monkeypatch, jsr, sides, (0x20, 0x809))
    assert ask.ask_copy_asymmetry(stack, ask.Asked("copy-asymmetry"))[0] is False
    assert not asked
    stack.synthesized[0].sides += (a_side(0x30, 0x809, "open"),)
    yes, found, _ = ask.ask_copy_asymmetry(stack, ask.Asked("copy-asymmetry"))
    assert yes and found.startswith("$0020-$0809 closed, $0030-$0809 open (copy of 2")
    assert asked == [(0x30, 0x819)]


def test_counterpart_needs_another_branch_of_the_same_opcode():
    """The closed side's own branch, or an instruction of another opcode, has no copy's side."""
    image = bytearray(0x40)
    image[0x20], image[0x30] = BNE, JSR
    assert ask.counterpart(image, (0x20, 0x26), (0x20, 0x22)) is None
    assert ask.counterpart(image, (0x20, 0x26), (0x30, 0x36)) is None
    image[0x30] = BNE
    assert ask.counterpart(image, (0x20, 0x26), (0x30, 0x36)) == (0x30, 0x36)
    assert ask.counterpart(image, (0x20, 0xFFFE), (0x30, 0x000E)) == (0x30, 0x000E)


def test_closings_are_the_last_passes_of_the_sides_it_holds_closed(monkeypatch):
    """synth run as the lift calls it: of two passes, only the closings of sides the result
    holds closed are kept, the last built of each."""
    first, second = ((0x20, 0x26), 1), ((0x20, 0x26), 2)

    def two_passes(*_args, **_kw):
        for key, tag in (first, ((0x30, 0x36), 1), second, ((0x40, 0x46), 2)):
            synth.Closing(key, (tag,), ())
        return SimpleNamespace(
            sides=(a_side(0x20, 0x26, "closed"), a_side(0x40, 0x46, "open"))
        )

    def lift(*_args, **_kw):
        synth.synth([], 0, (), None, quiet=True, tables=())
        raise AssertionError("the lift goes on past synth")

    monkeypatch.setattr(synth, "synth", two_passes)
    monkeypatch.setattr(ask.transliterate, "transliterate", lift)
    got, kw, closings = ask.Stack(b"").synthesized
    assert got.sides[0].branch == 0x20 and kw == {"quiet": True, "tables": ()}
    assert [(c.side, c.path) for c in closings] == [((0x20, 0x26), (2,))]
    assert synth.synth is two_passes and synth.Closing.__name__ == "Closing"
    assert not ask.closed_closings(None, closings)


def test_one_lift_gives_synth_and_info(monkeypatch):
    """synth's result and the lift's `info` come from one lift: synth runs once; a lift
    that fails after synth still answers the synth questions, and one with no synth none.
    """
    runs, result = [], SimpleNamespace(sides=())

    def counted(*_args, **_kw):
        runs.append(1)
        return result

    def lift(*_args, **_kw):
        got = synth.synth([], 0, (), None, quiet=True)
        return None, None, {"got": got}

    monkeypatch.setattr(synth, "synth", counted)
    monkeypatch.setattr(ask.transliterate, "transliterate", lift)
    stack = ask.Stack(b"")
    assert stack.synthesized[0] is result and stack.info == {"got": result}
    assert runs == [1] and synth.synth is counted

    def failing(*_args, **_kw):
        synth.synth([], 0, (), None)
        raise ValueError("after synth")

    monkeypatch.setattr(ask.transliterate, "transliterate", failing)
    stack = ask.Stack(b"")
    assert stack.synthesized[0] is result
    with pytest.raises(ValueError, match="after synth"):
        _ = stack.info
    monkeypatch.setattr(ask.transliterate, "transliterate", lambda *a, **k: (0, 0, {}))
    with pytest.raises(ask.Unasked, match="no synth"):
        _ = ask.Stack(b"").synthesized


def test_lift_counts_and_missing_stack_parts():
    """`info` counts against the threshold; a part the stack lacks leaves a question unasked."""
    stack = synthetic(info={"unbounded": [1, 2], "unmirrored": 0})
    assert ask.ask_lift_count(stack, ask.Asked("unbounded", least=2))[::2] == (True, 2)
    assert ask.ask_lift_count(stack, ask.Asked("unmirrored"))[0] is False
    with pytest.raises(ask.Unasked):
        ask.ask_lift_count(synthetic(), ask.Asked("unbounded"))
    with pytest.raises(ask.Unasked, match="no synthcopies.nothing"):
        ask.stack_has("synthcopies", "nothing")
    assert ask.stack_has("synth", "synth") is not None
    assert ask.hexes(range(8), 2) == "$0000 $0001 and 6 more"


def test_command_line_prints_one_line_and_a_cost(tune, tmp_path, capsys):
    """The exit status is the answer; ``--stack`` runs the question under a command."""
    psid, _, _ = tune
    sid = tmp_path / "t.sid"
    sid.write_bytes(psid)
    assert ask.main([str(sid), "open:10", "--cost"]) == ask.YES
    assert (
        capsys.readouterr().out
        == "yes open:10: 22 calls over 2 states; scope forever (default)\n"
        "reduce-cost: 22\n"
    )
    assert (
        ask.main([str(sid), "open:4096", "--snapshot", str(tmp_path / "snap")])
        == ask.NO
    )
    facts = pickle.loads((tmp_path / "snap" / "facts.pkl").read_bytes())
    assert facts.executed == ask.Stack(psid).song.executed
    assert pickle.loads((tmp_path / "snap" / "synth.pkl").read_bytes()).sides
    (tmp_path / "junk.sid").write_bytes(b"junk")
    assert (
        ask.main([str(tmp_path / "junk.sid"), "open", "--snapshot", str(tmp_path)]) == 2
    )
    env = f"PYTHONPATH={':'.join(sys.path)} {sys.executable}"
    assert ask.main([str(sid), "open:10", "--stack", env, "--cost"]) == ask.YES
    assert ask.main([str(sid), "open:10", "--unlike", env]) == ask.NO
    assert ask.main([str(sid), "open:10", "--unlike", "false"]) == ask.YES
    assert ask.main([str(sid), "open:10", "--unlike", "exit 2;"]) == ask.UNASKED
    assert ask.main([str(sid), "open:4096", "--unlike", "false"]) == ask.NO
    there = str(tmp_path / "there")
    assert (
        ask.main([str(sid), "nonsense", "--stack", env, "--snapshot", there])
        == ask.UNASKED
    )
    assert (tmp_path / "there" / "synth.pkl").exists()


def test_reprocheck_reports_each_property_and_fails_while_one_is_present(
    tune, tmp_path, capsys
):
    """One line per property; clean only where every judged property is absent."""
    psid, _, _ = tune
    (tmp_path / "t.sid").write_bytes(psid)
    rows = [
        {"name": "long", "sid": "t.sid", "question": "open:4096"},
        {"name": "short", "sid": "t.sid", "question": "open:10", "informational": True},
        {"name": "gone", "sid": "missing.sid", "question": "open:10"},
    ]
    config = tmp_path / "set.json"
    config.write_text(json.dumps(rows), "utf-8")
    assert reprocheck.main([str(config)]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("long: absent (")
    assert out[0].endswith(
        "open:4096: 1922 calls over 2 states; scope forever (default)"
    )
    assert out[1].startswith("short [informational]: present (")
    assert out[2].startswith("gone: unasked (")
    config.write_text(json.dumps(rows[:2]), "utf-8")
    assert reprocheck.main([str(config)]) == 0
    config.write_text(json.dumps([{**rows[1], "informational": False}]), "utf-8")
    assert reprocheck.main([str(config)]) == 1
    config.write_text(json.dumps(rows[:2]), "utf-8")
    env = f"PYTHONPATH={':'.join(sys.path)} {sys.executable}"
    assert (
        reprocheck.main([str(config), "--stack", f"here={env}", "--stack", "false"])
        == 1
    )
    assert reprocheck.main([str(config), "--stack", f"here={env}"]) == 0
    assert reprocheck.AWSTACK.format("DIR").endswith("tools/awstack.sh DIR python3")
