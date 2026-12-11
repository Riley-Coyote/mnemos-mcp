"""Codex runs the dream, chosen per agent (from quippy-dev's #13).

`mnemos hours runner codex [--model ID] --write` keeps, in the agent's
``choice.json``, that Codex runs its hours, and `mnemos hours runner
claude-code --write` that Claude Code does. Codex runs only the dream: while
it is the runner, its own hour and our hour can't be turned on, and `all` is
the dream. Switching to Codex takes the other two off when they're on and
schedules a dream that's on again, through Codex; switching turns nothing on.
Codex is asked first, reading only, whether it can run the dream, and a
switch it can't run changes nothing.

The model Codex runs it with is `mnemos life --model` (which the dream's
job carries), then MNEMOS_HOUR_MODEL, then the one kept for Codex, then the
memory's own when that isn't Claude (``life.codex_mind``). ``life.model`` is
Claude Code's, and Claude Code's hours are as they were.

Every scheduler here is the suite's fake (tests/conftest.py), and nothing
here runs Codex: its checks are recorded, not made.
"""

from __future__ import annotations

import io
import json
import plistlib
from pathlib import Path

import pytest

from mnemos import codex_dream, life
from mnemos.cli import main
from mnemos.setup import scheduler, state
from mnemos.simple_runtime import MnemosRuntime
from mnemos.store.sqlite_store import EngramStore

SCOPE = ["--agent-id", "nova", "--person-id", "riley", "--project-scope", "demo"]
NOVA = {"agent_id": "nova", "person_id": "riley", "project_scope": "demo"}
UPKEEP = {f"com.mnemos.nova.{name}" for name in ("maintain", "maintain-deep")}
MINE, OURS, DREAM = (f"com.mnemos.nova.hour-{kind}" for kind in ("mine", "ours", "dream"))


@pytest.fixture
def launchd(monkeypatch, os_scheduler):
    monkeypatch.setattr(scheduler, "detect_backend", lambda system=None: "launchd")
    return os_scheduler


@pytest.fixture
def clis(tmp_path, monkeypatch):
    """A claude and a codex command on PATH, and Codex's own checks recorded
    instead of made."""
    folder = tmp_path / "local-bin"
    folder.mkdir()
    for name in ("claude", "codex"):
        binary = folder / name
        binary.write_text("#!/bin/sh\nexit 0\n")
        binary.chmod(0o755)
    for name in ("MNEMOS_CLAUDE_BIN", "MNEMOS_CODEX_BIN", "MNEMOS_HOUR_MODEL", "CODEX_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PATH", str(folder))
    checked: list[tuple[str, str]] = []

    def catalog(model, config_dir=None):
        checked.append(("model", model))
        return {"models": [{"slug": model}]}

    def isolation(command, config_dir=None):
        checked.append(("isolation", command))
        return codex_dream.HOST_TOOL_FEATURES

    monkeypatch.setattr(codex_dream, "model_catalog", catalog)
    monkeypatch.setattr(codex_dream, "isolation", isolation)
    return folder, checked


def _plist(label: str) -> dict:
    return plistlib.loads((Path.home() / "Library" / "LaunchAgents" / f"{label}.plist").read_bytes())


def _hours(*words: str) -> int:
    return main(["hours", *words, *SCOPE])


def _store(signed_as: str = "") -> Path:
    """Nova's store, with a memory signed by ``signed_as`` when given."""
    db = Path.home() / ".mnemos" / "nova.db"
    EngramStore(db).close()
    runtime = MnemosRuntime(db_path=str(db), use_dedicated_model=False, **NOVA)
    try:
        if signed_as:
            runtime.capture("The harbour ledger is kept by the tide tables.", signed_as=signed_as)
    finally:
        runtime.close()
    return db


# ── 2. Codex runs only the dream ──


@pytest.mark.parametrize("kind", ["mine", "ours"])
@pytest.mark.parametrize("write", [[], ["--write"]])
def test_an_own_hour_or_our_hour_is_refused_while_codex_runs_them(launchd, clis, capsys, kind, write):
    state.record_hour_runner("nova", "codex", "gpt-test")

    assert _hours("on", kind, *write) == 1

    said = capsys.readouterr().err
    assert "Codex runs only the dream" in said
    assert "hours runner claude-code --write" in said
    assert "--handoff" in said
    assert launchd.loaded == set()


def test_all_is_the_dream_while_codex_runs_them(launchd, clis, capsys):
    state.record_hour_runner("nova", "codex", "gpt-test")

    assert _hours("on", "all", "--write") == 0

    said = capsys.readouterr().out
    assert "only the dream is turned on" in said
    assert launchd.loaded == {DREAM}
    args = _plist(DREAM)["ProgramArguments"]
    assert args[-7:] == ["life", "--hour", "dream", "--runner", "codex", "--model", "gpt-test"]
    env = _plist(DREAM)["EnvironmentVariables"]
    assert env["MNEMOS_CODEX_BIN"] == str(clis[0] / "codex") and "MNEMOS_CLAUDE_BIN" not in env
    assert clis[1] == [("model", "gpt-test"), ("isolation", str(clis[0] / "codex"))]


def test_a_dream_codex_cant_run_is_not_turned_on(launchd, clis, capsys, monkeypatch):
    state.record_hour_runner("nova", "codex", "gpt-test")

    def uncached(*args, **kwargs):
        raise ValueError("Codex has no cached catalog entry for gpt-test.")

    monkeypatch.setattr(codex_dream, "model_catalog", uncached)

    assert _hours("on", "dream", "--write") == 1

    assert "no cached catalog entry" in capsys.readouterr().err
    assert launchd.loaded == set()
    assert state.hours_choice("nova") is None


def test_daemon_install_hours_with_codex_schedules_only_the_dream(launchd, clis, capsys):
    state.record_hour_runner("nova", "codex", "gpt-test")

    assert main(["daemon", "install", *SCOPE, "--hours", "--write"]) == 0

    said = capsys.readouterr().out
    assert "Codex runs only the dream" in said and "OpenAI" in said
    assert launchd.loaded == UPKEEP | {DREAM}
    assert _plist(DREAM)["ProgramArguments"][-4:] == ["--runner", "codex", "--model", "gpt-test"]
    # Turning them off keeps who runs them.
    assert main(["daemon", "uninstall", *SCOPE, "--hours", "--write"]) == 0
    assert launchd.loaded == UPKEEP
    assert state.hour_runner("nova") == {"runner": "codex", "model": "gpt-test"}


def test_daemon_install_hours_changes_nothing_when_codex_cant_run_the_dream(
        launchd, clis, capsys, monkeypatch):
    state.record_hour_runner("nova", "codex", "gpt-test")

    def managed(*args, **kwargs):
        raise ValueError("Codex's managed policy requires hooks.")

    monkeypatch.setattr(codex_dream, "isolation", managed)

    assert main(["daemon", "install", *SCOPE, "--hours", "--write"]) == 1

    assert "managed policy" in capsys.readouterr().err
    assert launchd.loaded == set()


# ── 3. Choosing it: mnemos hours runner ──


def test_the_runner_preview_says_what_changes_and_what_it_costs_and_changes_nothing(
        launchd, clis, capsys):
    assert _hours("on", "all", "--write") == 0
    choice = state.hours_dir("nova") / state.CHOICE_FILE
    kept, plists = choice.read_bytes(), {label: _plist(label) for label in (MINE, OURS, DREAM)}
    capsys.readouterr()

    assert _hours("runner", "codex", "--model", "gpt-test") == 0

    said = capsys.readouterr().out
    assert "Codex, the dream only (was Claude Code)" in said
    assert "Codex's model: gpt-test (you chose it)" in said
    assert "its own hour: off (Codex runs only the dream)" in said
    assert "our hour: off (Codex runs only the dream)" in said
    assert "the dream: stays on at 03:30, now through Codex" in said
    assert "Codex account" in said and "goes to OpenAI" in said
    assert "This is a preview: nothing has changed" in said
    assert choice.read_bytes() == kept
    assert {label: _plist(label) for label in (MINE, OURS, DREAM)} == plists
    assert launchd.loaded == {MINE, OURS, DREAM}
    # Codex was asked, reading only, before anything was said.
    assert ("model", "gpt-test") in clis[1]


def test_the_runner_switches_to_codex_and_back(launchd, clis, capsys):
    assert _hours("on", "all", "--write") == 0
    claude_dream = _plist(DREAM)

    assert _hours("runner", "codex", "--model", "gpt-test", "--write") == 0

    assert launchd.loaded == {DREAM}
    assert _plist(DREAM)["ProgramArguments"][-4:] == ["--runner", "codex", "--model", "gpt-test"]
    assert "MNEMOS_CODEX_BIN" in _plist(DREAM)["EnvironmentVariables"]
    assert state.hour_runner("nova") == {"runner": "codex", "model": "gpt-test"}
    assert "Done:" in capsys.readouterr().out

    assert _hours("runner", "claude-code", "--write") == 0

    # The dream runs through Claude Code again, exactly as it did; switching
    # turned neither of the other two back on.
    assert launchd.loaded == {DREAM}
    assert _plist(DREAM) == claude_dream
    assert state.hour_runner("nova") == {"runner": "claude-code", "model": "gpt-test"}


def test_switching_turns_nothing_on(launchd, clis, capsys):
    assert _hours("runner", "codex", "--model", "gpt-test", "--write") == 0

    said = capsys.readouterr().out
    assert launchd.loaded == set()
    assert state.hour_runner("nova")["runner"] == "codex"
    assert state.hours_choice("nova") is None
    assert "Codex runs only the dream" in said


def test_switching_says_how_to_turn_the_dream_on(launchd, clis, capsys):
    assert _hours("runner", "codex", "--model", "gpt-test") == 0
    assert "hours on dream --write" in capsys.readouterr().out


def test_a_switch_codex_cant_run_changes_nothing(launchd, clis, capsys, monkeypatch):
    assert _hours("on", "all", "--write") == 0
    choice = state.hours_dir("nova") / state.CHOICE_FILE
    kept = choice.read_bytes()

    def old(*args, **kwargs):
        raise ValueError("Codex dreams require Codex CLI 0.167.0 or newer; no dream was launched.")

    monkeypatch.setattr(codex_dream, "isolation", old)

    for write in ([], ["--write"]):
        assert _hours("runner", "codex", "--model", "gpt-test", *write) == 1
        assert "0.167.0" in capsys.readouterr().err
    assert choice.read_bytes() == kept
    assert launchd.loaded == {MINE, OURS, DREAM}


def test_a_switch_without_codex_changes_nothing(launchd, clis, capsys):
    (clis[0] / "codex").unlink()

    assert _hours("runner", "codex", "--model", "gpt-test", "--write") == 1

    assert "codex command" in capsys.readouterr().err
    assert state.hour_runner("nova")["runner"] == "claude-code"


def test_a_memory_thats_claudes_needs_a_codex_model_chosen(launchd, clis, capsys):
    _store("claude-opus-5-5")

    assert _hours("runner", "codex", "--write") == 1

    assert "choose a Codex --model" in capsys.readouterr().err
    assert state.hour_runner("nova")["runner"] == "claude-code"


def test_a_memory_thats_another_models_dreams_as_it(launchd, clis, capsys):
    _store("gpt-5.5")

    assert _hours("runner", "codex", "--write") == 0

    assert "Codex's model: gpt-5.5 (its memory's own)" in capsys.readouterr().out
    # Nothing chosen: the dream's job names no model, and is decided as it starts.
    assert state.hour_runner("nova") == {"runner": "codex", "model": ""}
    assert ("model", "gpt-5.5") in clis[1]


@pytest.mark.parametrize("words,said", [
    (["runner", "gemini"], "claude-code (all three) or codex (the dream only)"),
    (["runner", "claude-code", "--model", "gpt-test"], "chooses Codex's model"),
    (["runner", "codex", "--model", "not a model"], "isn't a model id"),
])
def test_the_runner_command_refuses_what_it_cant_do(launchd, clis, capsys, words, said):
    assert _hours(*words, "--write") == 1
    assert said in capsys.readouterr().err
    assert not (state.hours_dir("nova") / state.CHOICE_FILE).exists()


def test_auto_takes_the_codex_model_out(launchd, clis, capsys):
    _store("gpt-5.5")
    state.record_hour_runner("nova", "codex", "gpt-test")

    assert _hours("runner", "codex", "--model", "auto", "--write") == 0

    assert state.hour_runner("nova") == {"runner": "codex", "model": ""}


def test_mnemos_hours_says_codex_runs_them(launchd, clis, capsys):
    state.record_hour_runner("nova", "codex", "gpt-test")

    assert _hours() == 0

    said = capsys.readouterr().out
    assert "They run through Codex, which runs only the dream" in said
    assert "hours runner claude-code --write" in said
    assert "Codex's model: gpt-test; you chose it" in said
    assert "OpenAI" in said and "Claude plan" not in said
    assert "hours on mine" not in said


# ── 4. Which model Codex runs ──


def test_codex_model_comes_from_the_flag_then_the_environment_then_the_kept_one_then_the_memory(
        monkeypatch):
    db = _store("gpt-5.5")
    state.set_configured_hour_model("claude-sonnet-5")  # Claude Code's choice, never Codex's

    assert life.codex_mind(db, NOVA)[0] == "gpt-5.5"
    state.record_hour_runner("nova", "codex", "kept-model")
    assert life.codex_mind(db, NOVA)[0] == "kept-model"
    monkeypatch.setenv("MNEMOS_HOUR_MODEL", "environment-model")
    assert life.codex_mind(db, NOVA)[0] == "environment-model"
    assert life.codex_mind(db, NOVA, model="flag-model")[0] == "flag-model"
    # A scheduled job has no MNEMOS_HOUR_MODEL of the shell that scheduled it.
    assert life.codex_mind(db, NOVA, environ={})[0] == "kept-model"


def test_a_memory_thats_claudes_or_empty_has_no_codex_model(monkeypatch):
    db = _store("claude-opus-5-5")
    state.set_configured_hour_model("gpt-5.5")  # life.model is Claude Code's, not Codex's

    model, _identity, why = life.codex_mind(db, NOVA)
    assert model == "" and "mostly claude-opus-5-5's" in why and "choose a Codex --model" in why

    empty = Path.home() / ".mnemos" / "empty.db"
    EngramStore(empty).close()
    assert life.codex_mind(empty, NOVA)[2].startswith("Choose a Codex model")


def test_a_named_mind_dreams_in_codex_as_itself(monkeypatch):
    db = _store()
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-wren-0001")
    runtime = MnemosRuntime(db_path=str(db), use_dedicated_model=False, **NOVA)
    try:
        runtime.introduce("gpt-5.5", "Wren")
    finally:
        runtime.close()
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    _store("Wren")

    assert life.codex_mind(db, NOVA) == ("gpt-5.5", "Wren", "")


def test_a_claude_hour_takes_no_model_flag():
    db = _store("claude-opus-5-5")

    record = life.run_hour("dream", db_path=str(db), **NOVA, model="gpt-test", dry_run=True,
                           out=io.StringIO())

    assert record["status"] == "failed" and "chooses the model Codex runs the dream with" in record["reason"]


# ── Claude Code's hours are as they were ──


def test_claude_codes_dream_is_unchanged_by_a_kept_codex_choice(clis, monkeypatch):
    db = _store("claude-opus-5-5")
    state.record_hour_runner("nova", "codex", "gpt-test")
    monkeypatch.setenv("MNEMOS_LIFE_MNEMOS_BIN", "/fixture/mnemos")
    out = io.StringIO()

    record = life.run_hour("dream", db_path=str(db), **NOVA, dry_run=True, out=out)

    said = out.getvalue()
    assert record["dry_run"] and record["model"] == "claude-opus-5-5"
    command = said.split("── command ──\n", 1)[1].splitlines()[0]
    assert command.startswith(str(clis[0] / "claude") + " --model claude-opus-5-5 --restricted")
    assert "codex" not in command and "MNEMOS_WAKE" not in said
    assert "── settings.json ──" in said and "model-catalog" not in said
    assert clis[1] == []  # Codex was never asked


def test_the_codex_dry_run_reaches_its_command(clis, monkeypatch, tmp_path):
    db = _store("gpt-5.5")
    monkeypatch.setenv("MNEMOS_LIFE_MNEMOS_BIN", "/fixture/mnemos")
    out = io.StringIO()

    record = life.run_hour("dream", db_path=str(db), **NOVA, runner="codex", model="gpt-test",
                           dry_run=True, out=out)

    said = out.getvalue()
    assert record["dry_run"] and record["model"] == "gpt-test" and record["runner"] == "codex"
    command = said.split("── command ──\n", 1)[1].splitlines()[0]
    assert command.startswith(str(clis[0] / "codex") + " exec --model gpt-test")
    assert "--ignore-user-config" in command
    mcp = json.loads(said.split("── mcp.json ──\n", 1)[1].split("\n\n── ", 1)[0])
    env = mcp["mcpServers"]["mnemos"]["env"]
    assert env["MNEMOS_SHARED_MEMORY"] == "off" and env["MNEMOS_WAKE"] == "light"
    assert "── model-catalog.json ──" in said


# ── Found in review ──


@pytest.mark.parametrize("kind", ["mine", "ours"])
def test_switching_to_codex_with_only_mine_or_ours_on_finds_codex_itself(launchd, clis, capsys, kind):
    # The dream is off, so the switch reschedules nothing: Codex is still
    # found and asked, and the hour that's on comes off.
    _store()
    assert _hours("on", kind, "--write") == 0
    capsys.readouterr()

    assert _hours("runner", "codex", "--model", "gpt-test", "--write") == 0, capsys.readouterr().err

    assert {MINE, OURS, DREAM}.isdisjoint(launchd.loaded)
    assert state.hour_runner("nova") == {"runner": "codex", "model": "gpt-test"}
    assert ("isolation", str(clis[0] / "codex")) in clis[1]


def test_auto_checks_the_model_the_dream_will_run_not_the_one_it_replaces(launchd, clis, capsys):
    _store("gpt-5.5")
    state.record_hour_runner("nova", "codex", "old-model")

    assert _hours("runner", "codex", "--model", "auto") == 0

    assert "Codex's model: gpt-5.5 (its memory's own)" in capsys.readouterr().out
    assert ("model", "gpt-5.5") in clis[1]
    assert ("model", "old-model") not in clis[1]


@pytest.mark.parametrize("signed_as", ["", "claude-opus-5-5"])
def test_auto_with_no_model_of_its_own_is_refused_in_words(launchd, clis, capsys, signed_as):
    _store(signed_as)
    state.record_hour_runner("nova", "codex", "old-model")

    assert _hours("runner", "codex", "--model", "auto", "--write") == 1

    said = capsys.readouterr().err
    assert "The hours can't be switched to Codex yet" in said and "--model" in said
    assert state.hour_runner("nova") == {"runner": "codex", "model": "old-model"}
    assert not any(check == "model" for check, _ in clis[1])


@pytest.mark.parametrize("write", [[], ["--write"]])
def test_the_runner_on_windows_says_plainly_the_hours_cant_run_here(clis, capsys, monkeypatch, write):
    # Windows: no scheduler Mnemos can use, and no fcntl for the runner.
    import sys

    monkeypatch.setattr(scheduler, "detect_backend", lambda system=None: "unsupported")
    monkeypatch.setitem(sys.modules, "fcntl", None)
    monkeypatch.delitem(sys.modules, "mnemos.life", raising=False)

    assert _hours("runner", "codex", "--model", "gpt-test", *write) == 1

    said = capsys.readouterr()
    assert "no scheduler Mnemos can use" in said.err and "Traceback" not in said.err + said.out
    assert not (state.hours_dir("nova") / state.CHOICE_FILE).exists()
    assert _hours("on", "dream", *write) == 1
    assert "no scheduler Mnemos can use" in capsys.readouterr().err


def test_the_codex_check_without_the_runner_says_so(clis, monkeypatch):
    import sys

    from mnemos import cli

    monkeypatch.setitem(sys.modules, "fcntl", None)
    monkeypatch.delitem(sys.modules, "mnemos.life", raising=False)
    monkeypatch.delattr(sys.modules["mnemos"], "life", raising=False)
    scope = cli._cli_scope(cli.argparse.Namespace(db_path=None, agent_id="nova", person_id="riley",
                                                  project_scope="demo"))
    model, why = cli._codex_ready(scope, "gpt-test")
    assert model == "" and "can't run on this system" in why and "macOS and Linux" in why
