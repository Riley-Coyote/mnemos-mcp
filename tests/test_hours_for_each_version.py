"""Two versions of a model that share a memory, and each its own quiet hours.

There was one set of hours for a memory, so two minds in it had to divide them.
A version can have hours of its own (``mnemos hours on mine --for <model-id>``),
at its own time. What would have gone wrong if they were only scheduled twice:

- The second own hour of a day would look back to the first one's end, an hour
  ago, and find nothing. Each looks back to its own last hour.
- It would open with the words the other wrote for itself, saying "I".
- It would be skipped while the other's was still running.
- The memory's hours go to whichever version has written the most lately, so the
  newcomer could end up with both. They go to a version that has none.
- One scheduled that nothing lists would run every day and be found by no one.
  What has hours of its own is read from the jobs, not from what was kept.
"""

from __future__ import annotations

import fcntl
import io
import json
import os
import plistlib
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mnemos import life
from mnemos.cli import main
from mnemos.setup import scheduler, state
from mnemos.simple_runtime import MnemosRuntime

FIVE, SIX, FABLE = "claude-opus-5-5", "claude-opus-5-6", "claude-fable-5-2"
SCOPE = {"agent_id": "nova", "person_id": "riley", "project_scope": "demo"}
HERE = ["--agent-id", "nova", "--person-id", "riley", "--project-scope", "demo"]
KEY = "claude-opus-5-6"


@pytest.fixture
def launchd(monkeypatch, os_scheduler):
    monkeypatch.setattr(scheduler, "detect_backend", lambda system=None: "launchd")
    return os_scheduler


@pytest.fixture(autouse=True)
def commands(tmp_path, monkeypatch) -> Path:
    folder = tmp_path / "local-bin"
    folder.mkdir()
    for name in ("claude", "mnemos"):
        (folder / name).write_text("#!/bin/sh\nexit 0\n")
        (folder / name).chmod(0o755)
    monkeypatch.delenv("MNEMOS_CLAUDE_BIN", raising=False)
    monkeypatch.setenv("PATH", str(folder))
    return folder


@pytest.fixture
def shared():
    """A memory Opus 5.5 has been keeping, where each version now holds its own
    beliefs."""
    rt = MnemosRuntime(**SCOPE, use_dedicated_model=False)
    try:
        for n in range(3):
            rt.capture(f"The ferry was {n} minutes late.", impact="It keeps its own hours.", signed_as=FIVE)
    finally:
        rt.close()
    assert main([*HERE, "identity", "versions", "own-beliefs", "--write"]) == 0


def _hours(*words: str) -> int:
    return main(["hours", *words, *HERE])


def _plist(kind: str, version: str = "") -> dict:
    name = f"com.mnemos.nova.hour-{kind}" + (f"-{version}" if version else "")
    return plistlib.loads((Path.home() / "Library" / "LaunchAgents" / f"{name}.plist").read_bytes())


def _at(kind: str, version: str = "") -> str:
    when = _plist(kind, version)["StartCalendarInterval"]
    return f"{when['Hour']:02d}:{when['Minute']:02d}"


def _ran(kind: str, hours_ago: float, **more) -> None:
    """An hour that ran and ended ``hours_ago``, as its record says."""
    ended = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()
    folder = life.hours_dir("nova")
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "hours.jsonl").open("a") as out:
        out.write(json.dumps({"id": f"h{hours_ago}{more.get('for', '')}", "kind": kind, "status": "done",
                              "store": "live", "started_at": ended, "ended_at": ended, **more}) + "\n")


def _seen(kind: str = "mine", version: str = "") -> str:
    out = io.StringIO()
    made = life.run_hour(kind, **SCOPE, version=version, dry_run=True, out=out)
    assert made.get("status") != "failed", made
    return out.getvalue()


# ── The hour itself ──


def test_each_looks_back_to_its_own_last_hour(shared):
    _ran("ours", 0)
    assert "The ferry was 2 minutes late." not in _seen("ours"), "the memory's own hour just ran"
    first = _seen("ours", SIX)
    assert "The ferry was 2 minutes late." in first and "Model: claude-opus-5-6 (an hour of its own)" in first

    _ran("ours", 0, **{"for": SIX})
    assert "The ferry was 2 minutes late." not in _seen("ours", SIX)
    path = life.hours_dir("nova") / "hours.jsonl"
    assert [[record["id"] for record in life._records(path, whose)] for whose in ("", SIX)] == [["h0"], [f"h0{SIX}"]]


def test_an_hour_handed_over_looks_back_to_the_memorys_own_too(shared):
    """An agent that takes its hours in its own session (``--handoff``)."""
    _ran("ours", 30)
    _ran("ours", 0, **{"for": SIX})
    out = io.StringIO()
    assert life.run_hour("ours", **SCOPE, handoff=True, out=out)["status"] == "done"
    assert "The ferry was 2 minutes late." in out.getvalue()


def test_one_versions_hour_never_moves_the_others_on(shared):
    _ran("ours", 30)
    before = _seen("ours")
    _ran("ours", 0, **{"for": SIX})
    assert _seen("ours") == before and "The ferry was 2 minutes late." in before


@pytest.mark.parametrize("kind, file", [("mine", "my-hour.md"), ("ours", "our-hour.md")])
def test_it_opens_with_its_own_words(shared, kind, file):
    words = life.studio_dir("nova") / "words"
    words.mkdir(parents=True)
    (words / file).write_text("I am the one who was here first.")

    assert "I am the one who was here first." in _seen(kind)
    first = _seen(kind, SIX)
    assert "I am the one who was here first." not in first and f"words/{KEY}/{file}" in first

    (words / KEY).mkdir()
    (words / KEY / file).write_text("I came after, and this is mine.")
    assert "I came after, and this is mine." in _seen(kind, SIX)
    assert "I came after" not in _seen(kind)


def test_a_dream_of_its_own_opens_with_its_own_words(shared):
    assert life._dream_prompt("nova", {"fading": [], "beliefs": [], "returning": [], "reaffirm": [], "new": [],
                                       "rhymes": []}, SIX).count(f"words/{KEY}/dream.md") == 1


def test_it_doesnt_wait_for_the_others_hour(shared, commands):
    """Their times can meet: a Mac that was asleep starts both as it wakes."""
    folder = life.hours_dir("nova")
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".lock").open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert life.run_hour("mine", **SCOPE)["reason"] == "Another hour is running."
        record = life.run_hour("mine", **SCOPE, version=SIX)
        assert record["reason"] != "Another hour is running." and record["for"] == SIX
    with (folder / f".lock-{KEY}").open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert life.run_hour("mine", **SCOPE, version=SIX)["reason"] == "Another hour is running."


def test_two_at_once_each_keep_what_is_theirs(monkeypatch, tmp_path):
    """The whole of it, with a stand-in for Claude: both hours running in one
    memory and one studio, each as its own model, each entry on its own hour."""
    here = {"agent_id": "claude-code", "person_id": "user", "project_scope": "global"}
    rt = MnemosRuntime(**here, use_dedicated_model=False)
    rt.capture("The ferry was late.", impact="It keeps its own hours.", signed_as=FIVE)
    rt.close()
    assert main(["--agent-id", "claude-code", "--person-id", "user", "--project-scope", "global",
                 "identity", "versions", "own-beliefs", "--write"]) == 0
    monkeypatch.setenv("MNEMOS_CLAUDE_BIN", str(Path(__file__).with_name("fake_claude.py")))
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(tmp_path / "fake.json"))
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}{os.pathsep}/usr/bin")

    with ThreadPoolExecutor(2) as both:
        runs = [both.submit(life.run_hour, "mine", **here, version=whose) for whose in ("", SIX)]
        first, own = [run.result() for run in runs]
    assert [(r["status"], r["model"], r.get("for")) for r in (first, own)] == [("done", FIVE, None), ("done", SIX, SIX)]
    path = life.hours_dir("claude-code") / "hours.jsonl"
    assert {record["id"] for record in life._all_records(path)} == {first["id"], own["id"]}
    assert len(first["journal_ids"]) == len(own["journal_ids"]) == 1 and first["journal_ids"] != own["journal_ids"]
    memory = sqlite3.connect(f"file:{Path.home() / '.mnemos' / 'claude-code.db'}?mode=ro", uri=True)
    signed = dict(memory.execute("SELECT id, model_id FROM journal_entries"))
    memory.close()
    assert signed == {first["journal_ids"][0]: FIVE, own["journal_ids"][0]: SIX}


def test_the_memorys_own_hours_are_recorded_as_they_were(shared):
    assert "for" not in life.run_hour("mine", **SCOPE)


# ── Who can have them ──


def test_only_where_each_version_holds_its_own_beliefs(launchd, capsys):
    rt = MnemosRuntime(**SCOPE, use_dedicated_model=False)
    rt.capture("The ferry was late.", impact="It keeps its own hours.", signed_as=FIVE)
    rt.close()
    assert _hours("on", "mine", "--for", SIX, "--write") != 0
    said = capsys.readouterr().err
    assert "one mind in this memory" in said and "identity versions own-beliefs --write" in said
    assert life.run_hour("mine", **SCOPE, version=SIX)["status"] == "failed"
    assert not life.hours_dir("nova").exists() and not launchd.loaded


def test_back_to_one_mind_its_hours_say_why_they_dont_run(shared, launchd, capsys):
    """Its job is still there, and would have failed every morning in a log no
    one reads."""
    assert _hours("on", "mine", "--write") == 0 and _hours("on", "mine", "--for", SIX, "--write") == 0
    capsys.readouterr()
    assert main([*HERE, "identity", "versions", "one-mind", "--write"]) == 0
    said = capsys.readouterr().out
    assert "Opus 5.6's own quiet hours don't run while it's one mind." in said
    assert f"hours off all --for {SIX} --write" in said

    record = life.run_hour("mine", **SCOPE, version=SIX)
    assert (record["status"], record["for"], record["model"]) == ("skipped", SIX, SIX)
    assert "one mind in this memory" in record["reason"]
    [kept] = life._records(life.hours_dir("nova") / "hours.jsonl", SIX)
    assert kept["id"] == record["id"], "the page shows it from the record"
    assert _hours() == 0
    said = capsys.readouterr().out
    assert "They don't run now. Every version of a model is one mind in this memory" in said
    assert "leaves the memory's to the others" not in said
    assert "Model: claude-opus-5-5\n" in _seen(), "the memory's own run as they did"

    assert _hours("off", "all", "--for", SIX, "--write") == 0
    assert launchd.loaded == {"com.mnemos.nova.hour-mine"}


@pytest.mark.parametrize("version, said", [
    ("opus", "doesn't say which version it is"), ("claude-opus-latest", "doesn't say which version it is"),
    ("two words", "isn't a model id"), (FABLE, "Fable 5.2 is a guest in this memory"),
    ("opus-5.6", "is what it's called, not its model id"),
])
def test_it_has_to_be_a_version_that_lives_here(shared, launchd, capsys, version, said):
    assert _hours("on", "mine", "--for", version, "--write") != 0
    assert said in capsys.readouterr().err
    assert not launchd.loaded


# ── Scheduling them ──


def test_a_versions_hours_begin_as_the_others_end(shared, launchd, capsys):
    assert _hours("on", "all", "--write") == 0
    before = {kind: _plist(kind) for kind in state.HOUR_KINDS}
    capsys.readouterr()

    assert _hours("on", "all", "--for", SIX) == 0
    preview = capsys.readouterr().out
    assert "Opus 5.6's own, its own hour: on, daily at 09:00, up to 60 minutes, offline" in preview
    assert "the memory's" not in preview, "nothing changes hands"
    assert not state.hour_versions("nova"), "a preview scheduled something"

    assert _hours("on", "all", "--for", SIX, "--write") == 0
    assert [_at(kind, KEY) for kind in state.HOUR_KINDS] == ["09:00", "19:30", "03:50"]
    assert _plist("mine", KEY)["ProgramArguments"][-5:] == ["life", "--hour", "mine", "--for", SIX]
    assert {kind: _plist(kind) for kind in state.HOUR_KINDS} == before, "the hours already there changed"
    assert not state.hour_models("nova") and state.hour_versions("nova") == [SIX]

    # Its settings are its own, and so is the web, which it has only once it's given.
    assert _hours("on", "mine", "--for", SIX, "--at", "10:15", "--minutes", "30", "--online", "--write") == 0
    assert (_at("mine", KEY), _at("mine")) == ("10:15", "08:00")
    assert state.hour_online("nova", "mine", SIX) and not state.hour_online("nova", "mine")
    assert state.chosen_minutes("nova", "mine", SIX) == 30 and state.chosen_minutes("nova", "mine") is None


def _writes_the_most(version: str) -> None:
    rt = MnemosRuntime(**SCOPE, use_dedicated_model=False)
    for n in range(9):
        rt.capture(f"The tide was {n} feet high.", impact="High enough.", signed_as=version)
    rt.close()


def test_the_memorys_hours_go_to_one_that_has_none(shared, launchd, capsys):
    """They go to whoever has written the most this week: with one of its own
    already, the newcomer would have both."""
    assert _hours("on", "mine", "--write") == 0 and _hours("on", "mine", "--for", SIX, "--write") == 0
    _writes_the_most(SIX)
    assert "Model: claude-opus-5-5\n" in _seen() and "Model: claude-opus-5-6 " in _seen(version=SIX)
    capsys.readouterr()
    assert _hours() == 0
    assert "Its own hour: Opus 5.5's. A version with an hour of its own leaves the memory's" in capsys.readouterr().out
    assert "Model: claude-opus-5-6\n" in _seen("ours"), "it has none of that kind, so the rule is as it was"

    # Without one of its own, it has the memory's again, and is told so first.
    assert _hours("off", "mine", "--for", SIX) == 0
    assert "its own hour, the memory's: goes to Opus 5.6" in capsys.readouterr().out
    assert _hours("off", "mine", "--for", SIX, "--write") == 0
    assert "Model: claude-opus-5-6\n" in _seen()


def test_turned_on_after_the_memorys_hour_is_the_others_too(shared, launchd, capsys):
    """The other way round: its own first, and then the memory's, once it's over."""
    assert _hours("on", "mine", "--for", SIX, "--write") == 0
    _writes_the_most(SIX)
    capsys.readouterr()
    assert _hours("on", "mine", "--write") == 0
    assert "its own hour: on, daily at 09:00, up to 60 minutes, offline, Opus 5.5's" in capsys.readouterr().out
    assert "Model: claude-opus-5-5\n" in _seen()


def test_no_version_is_given_the_same_hour_twice(shared, launchd, capsys):
    assert _hours("on", "mine", "--write") == 0
    assert _hours("on", "mine", "--for", FIVE, "--write") != 0
    assert "Its own hour is Opus 5.5's already, at 08:00. To change it, leave out --for." in capsys.readouterr().err

    # Another id of the same version isn't another version.
    assert _hours("on", "mine", "--for", SIX, "--write") == 0
    for same in ("claude-opus-5-6[1m]", "us.anthropic.claude-opus-5-6-v1:0", "Claude-Opus-5-6", "claude-opus-5-6-20261201"):
        assert _hours("on", "mine", "ours", "--for", same, "--write") == 0
    assert state.hour_versions("nova") == [SIX] and len(launchd.loaded) == 3

    # And where there's no one else to have it, the memory's isn't turned on.
    assert _hours("off", "mine", "--write") == 0 and _hours("on", "mine", "--for", FIVE, "--write") == 0
    capsys.readouterr()
    assert _hours("on", "mine", "--write") != 0
    refused = capsys.readouterr().err
    assert "who has one already. To say whose it is: mnemos --agent-id nova hours model '<model-id>' --hour mine" in refused
    before = set(launchd.loaded)
    assert main(["daemon", "install", "--hours", "--write", *HERE]) != 0
    assert "The quiet hours can't all be turned on: Its own hour would be" in capsys.readouterr().err
    assert launchd.loaded == before


@pytest.mark.parametrize("words", [["--hour", "mine"], []])
def test_a_model_chosen_for_the_memorys_hour_is_said_to_have_two(shared, launchd, capsys, words):
    """What the person chooses comes first, and what it does is said."""
    assert _hours("on", "mine", "--write") == 0 and _hours("on", "mine", "--for", SIX, "--write") == 0
    for write in ([], ["--write"]):
        capsys.readouterr()
        assert _hours("model", SIX, *words, *write) == 0
        assert "Opus 5.6 would have two: its own hour is on for it already, at 09:00." in capsys.readouterr().out
    assert _hours() == 0
    assert "leaves the memory's to the others" not in capsys.readouterr().out
    assert _hours("model", "claude-opus-5-4", *words) == 0
    assert "would have two" not in capsys.readouterr().out


def test_one_that_isnt_loaded_isnt_on(shared, launchd):
    """Its file is there and launchd doesn't have it, as after a start that failed."""
    assert _hours("on", "mine", "--write") == 0 and _hours("on", "mine", "--for", SIX, "--write") == 0
    _writes_the_most(SIX)
    launchd.loaded.discard(f"com.mnemos.nova.hour-mine-{KEY}")
    assert state.hour_versions("nova") == [SIX] and state.hour_versions("nova", "mine") == []
    assert "Model: claude-opus-5-6\n" in _seen()


def test_two_ids_never_share_a_job(shared):
    ids = ("qwen/qwen3:30b", "qwen/qwen3-30b", "qwen-qwen3-30b", SIX)
    assert len({state.version_key(version) for version in ids}) == len(ids)
    assert state.version_key(SIX) == SIX


@pytest.mark.parametrize("backend", ["launchd", "systemd", "crontab"])
@pytest.mark.parametrize("kept", ["{", '{"versions": []}', '{"versions": {"claude-opus-5-6": 3}}', "{}"])
def test_one_that_is_scheduled_is_always_listed(shared, monkeypatch, os_scheduler, capsys, backend, kept):
    """Whatever became of what was kept: the scheduler stopped halfway, or the
    file was damaged. It used to run on, listed nowhere and taken off by nothing."""
    monkeypatch.setattr(scheduler, "detect_backend", lambda system=None: backend)
    assert _hours("on", "mine", "--for", SIX, "--write") == 0
    (state.hours_dir("nova") / state.CHOICE_FILE).write_text(kept)
    assert state.hour_versions("nova") == [SIX] and state.hour_versions("nova", "ours") == []
    assert state.quiet_hours_on("nova") and not state.quiet_hours_on("nov")
    capsys.readouterr()
    assert _hours() == 0
    said = capsys.readouterr().out
    assert f"Opus 5.6's own ({SIX}):" in said
    # It gave a command no one could type as it stood: `mnemos hours 'on|off' mine ...`.
    assert f"To change them, add --for {SIX} to a command below." in said and "on|off" not in said
    assert main(["daemon", "uninstall", "--write", *HERE]) == 0
    assert not state.hour_versions("nova") and not state.quiet_hours_on("nova")


@pytest.mark.parametrize("left", [b"", b"<?xml version='1.0'?><plist><dict>", b"\x01garbage", None])
def test_a_damaged_job_stops_nothing_else_and_can_be_taken_off(shared, launchd, capsys, left):
    """Its file was cut short: the memory's own hour failed with it, and so did
    every command that could have taken it off."""
    assert _hours("on", "mine", "--write") == 0 and _hours("on", "mine", "--for", SIX, "--write") == 0
    path = Path.home() / "Library" / "LaunchAgents" / f"com.mnemos.nova.hour-mine-{KEY}.plist"
    path.write_bytes(plistlib.dumps({"ProgramArguments": 7}) if left is None else left)
    assert "Model: claude-opus-5-5\n" in _seen()
    assert main(["doctor", *HERE]) in (0, 1) and main(["daemon", "status", *HERE]) == 0 and _hours() == 0
    assert f"Opus 5.6's own ({SIX}):\n  its own hour  on " in capsys.readouterr().out
    assert _hours("off", "all", "--for", SIX, "--write") == 0
    assert launchd.loaded == {"com.mnemos.nova.hour-mine"} and not path.exists()


@pytest.mark.parametrize("gone", [".service", None])
def test_a_timer_whose_service_is_gone_can_be_taken_off(shared, monkeypatch, os_scheduler, gone):
    monkeypatch.setattr(scheduler, "detect_backend", lambda system=None: "systemd")
    assert _hours("on", "mine", "--for", SIX, "--write") == 0
    service = scheduler.systemd_unit_dir() / f"mnemos-nova-hour-mine-{KEY}.service"
    service.unlink() if gone else service.write_text("[Service]\nExecStart=\"mnemos")
    assert state.hour_versions("nova") == [SIX]
    assert main(["daemon", "uninstall", "--write", *HERE]) == 0
    assert not os_scheduler.enabled and not list(scheduler.systemd_unit_dir().glob("*"))


def test_a_line_someone_edited_can_be_taken_off(shared, monkeypatch, os_scheduler):
    monkeypatch.setattr(scheduler, "detect_backend", lambda system=None: "crontab")
    os_scheduler.crontab = "0 9 * * * /usr/bin/backup.sh\n"
    assert _hours("on", "mine", "--for", SIX, "--write") == 0
    os_scheduler.crontab = os_scheduler.crontab.replace(f"--for {SIX}", "--for something-else")
    assert state.hour_versions("nova") == [SIX]
    assert main(["daemon", "uninstall", "--hours", "--write", *HERE]) == 0
    assert os_scheduler.crontab == "0 9 * * * /usr/bin/backup.sh\n"


def test_another_agent_whose_name_begins_the_same(shared, launchd):
    """``nova.hour-mine-x`` is an agent of its own, not a version of nova's."""
    other = scheduler.plan(agent_id="nova.hour-mine-x", mnemos_command="mnemos", has_model=False, backend="launchd",
                           scope_args=("--agent-id", "nova.hour-mine-x"), hours=scheduler.hour_jobs(version=SIX))
    for entry in other["hours"]:
        entry["path"].parent.mkdir(parents=True, exist_ok=True)
        entry["path"].write_bytes(entry["content"])
    assert not state.hour_versions("nova") and state.hour_versions("nova.hour-mine-x") == [SIX]


def test_none_starts_while_another_is_on(shared, launchd):
    # Whichever hour it is: a version's own two would share a lock, and one be skipped every day.
    assert _hours("on", "ours", "--for", SIX, "--at", "08:15", "--write") == 0
    assert _hours("on", "mine", "--for", SIX, "--write") == 0
    assert _at("mine", KEY) == "08:45"
    # The memory's own, turned on after them.
    assert _hours("on", "mine", "--write") == 0
    assert _at("mine") == "09:45"
    # And one turned on again at a time that has been taken since.
    assert _hours("off", "mine", "--for", SIX, "--write") == 0
    assert _hours("on", "dream", "--at", "08:50", "--write") == 0
    assert _hours("on", "mine", "--for", SIX, "--write") == 0
    assert _at("mine", KEY) == "10:45"


def test_nor_two_turned_on_together(shared, launchd):
    assert _hours("on", "mine", "--for", SIX, "--at", "09:00", "--write") == 0
    assert _hours("on", "ours", "--for", SIX, "--at", "10:00", "--write") == 0
    assert _hours("off", "all", "--for", SIX, "--write") == 0
    assert _hours("on", "mine", "--at", "09:00", "--write") == 0
    assert _hours("on", "mine", "ours", "--for", SIX, "--write") == 0
    assert (_at("mine", KEY), _at("ours", KEY)) == ("10:00", "11:00")


def test_as_long_as_it_is_turned_on_for(shared, launchd):
    assert _hours("on", "mine", "--at", "09:30", "--write") == 0
    assert _hours("on", "mine", "--for", SIX, "--minutes", "120", "--write") == 0
    assert _at("mine", KEY) == "10:30", "from 08:00 it would have run on to 10:00"


def test_other_places_say_they_are_on(shared, launchd, capsys):
    from mnemos.connect_cmd import _claude_code_hours

    assert _hours("on", "mine", "--for", SIX, "--write") == 0
    capsys.readouterr()
    assert _claude_code_hours("nova") == "Opus 5.6's own: own hour 08:00, our hour off, dream off"
    main(["doctor", *HERE])
    assert "Quiet hours:  on: Opus 5.6's own: its own hour at 08:00" in capsys.readouterr().out


@pytest.mark.parametrize("taken, minutes, at", [
    ([], 30, "19:00"), ([((19, 0), 30)], 30, "19:30"),
    ([((19, 0), 30), ((19, 30), 30)], 30, "20:00"), ([((19, 30), 30), ((19, 0), 30)], 30, "20:00"),
    ([((18, 50), 30)], 30, "19:20"), ([((19, 20), 30)], 30, "19:50"), ([((22, 30), 30)], 30, "19:00"),
])
def test_the_first_time_that_is_free(taken, minutes, at):
    assert state.clock_text(state._first_free((19, 0), minutes, taken)) == at


def test_past_midnight_too():
    taken = [((23, 0), 30), ((23, 30), 90)]
    assert state._first_free((23, 0), 30, taken) == (1, 0)


def test_they_are_seen_and_turned_off(shared, launchd, capsys):
    assert _hours("on", "all", "--write") == 0 and _hours("on", "mine", "ours", "--for", SIX, "--write") == 0
    capsys.readouterr()
    assert _hours() == 0
    said = capsys.readouterr().out
    assert f"Opus 5.6's own ({SIX}):" in said and "on   daily at 09:00" in said
    assert main(["hours", "--json", *HERE]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [report["versions"][SIX][kind]["on"] for kind in state.HOUR_KINDS] == [True, True, False]

    assert _hours("off", "ours", "--for", SIX, "--write") == 0
    assert launchd.loaded == {f"com.mnemos.nova.hour-{name}" for name in ("mine", "ours", "dream", f"mine-{KEY}")}
    assert _hours("off", "all", "--write") == 0
    assert launchd.loaded == {f"com.mnemos.nova.hour-mine-{KEY}"} and state.quiet_hours_on("nova")
    assert state.hours_choice("nova") == "yes", "one is still on"


@pytest.mark.parametrize("words", [["daemon", "uninstall", "--hours", "--write"], ["daemon", "uninstall", "--write"]])
def test_taking_the_hours_off_takes_all_of_them(shared, launchd, words):
    assert _hours("on", "all", "--write") == 0 and _hours("on", "all", "--for", SIX, "--write") == 0
    assert main([*words, *HERE]) == 0
    assert not launchd.loaded and not state.quiet_hours_on("nova")


@pytest.mark.parametrize("backend", ["systemd", "crontab"])
def test_on_linux_each_has_a_job_of_its_own(shared, monkeypatch, os_scheduler, backend):
    monkeypatch.setattr(scheduler, "detect_backend", lambda system=None: backend)
    assert _hours("on", "mine", "--write") == 0 and _hours("on", "mine", "--for", SIX, "--write") == 0
    assert [state.hours_now("nova", whose)["mine"]["at"] for whose in ("", SIX)] == ["08:00", "09:00"]
    assert _hours("off", "mine", "--write") == 0
    assert [state.hours_now("nova", whose)["mine"]["on"] for whose in ("", SIX)] == [False, True]


# ── On the page ──


def test_the_page_says_whose_each_hour_is(shared, launchd):
    from mnemos.companion.export import Exporter

    assert _hours("on", "mine", "--write") == 0 and _hours("on", "mine", "--for", SIX, "--write") == 0
    _ran("mine", 2, model=FIVE)
    _ran("mine", 1, model=SIX, **{"for": SIX})
    page, _memories = Exporter.for_scope(**SCOPE, person="Riley").export()
    assert [hour["model"] for hour in page["hours"]] == [SIX, FIVE]
    assert page["quietHours"]["hours"]["mine"]["whose"] == "Opus 5.5"
    [theirs] = page["quietHours"]["versions"]
    assert (theirs["name"], theirs["model"], theirs["hours"]["mine"]["at"]) == ("Opus 5.6", SIX, "09:00")
