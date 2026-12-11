"""`mnemos uninstall` takes Mnemos out as cleanly as setup put it in.

Setup writes hooks into Claude Code's settings and Codex's hooks, registers the
server with Claude Code, Codex or Claude Desktop, and schedules jobs. Until
2026-10-16 only the jobs could be removed: a person who wanted Mnemos gone had
to edit their harness's settings by hand. Now one command removes Mnemos's own
entries, and only those: anyone else's hooks and servers stay, and the memories
stay too, because they are the agent's. Without --write it only says what it
would do.

Since 2026-11-18 it takes Mnemos out of one agent at a time (`mnemos uninstall
codex`), and every agent at once only with --all. Before, the only form took it
out of every agent, and connect pointed anyone moving one agent onto a memory of
its own at it: following that advice cut every other mind on the machine off from
its memory.
"""

import json
import os
import stat
from pathlib import Path

import pytest

from mnemos import cli


def _mnemos_hooks(bin_path: str) -> dict:
    return {
        "SessionStart": [{"matcher": "*", "hooks": [
            {"type": "command", "command": f"{bin_path} hook session-start", "timeout": 15}]}],
        "UserPromptSubmit": [{"hooks": [
            {"type": "command", "command": f"{bin_path} hook prompt || true", "timeout": 2}]}],
    }


FOREIGN = {"matcher": "*", "hooks": [{"type": "command", "command": "/usr/local/bin/other-tool start"}]}


@pytest.fixture
def setup_done(tmp_path, monkeypatch):
    """A machine where Mnemos was set up for Claude Code, Codex and Claude
    Desktop, beside another tool's hook and server, with a fake `claude` and
    `codex` that record what they were asked."""
    home = Path(os.environ["HOME"])
    config = tmp_path / "claude-config"
    config.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    hooks = _mnemos_hooks("/opt/bin/mnemos")
    hooks["SessionStart"].append(FOREIGN)
    (config / "settings.json").write_text(json.dumps({"model": "opus", "hooks": hooks}))
    codex = home / ".codex"
    codex.mkdir()
    (codex / "hooks.json").write_text(json.dumps({"hooks": {
        "SessionStart": [_mnemos_hooks("/opt/bin/mnemos")["SessionStart"][0], FOREIGN]}}))
    desktop = tmp_path / "claude_desktop_config.json"
    desktop.write_text(json.dumps({"mcpServers": {
        "mnemos": {"command": "/opt/bin/mnemos", "args": ["serve"]},
        "other": {"command": "/usr/local/bin/other-server"},
    }}))
    monkeypatch.setattr(cli, "_claude_desktop_config_path", lambda: desktop)
    memory = home / ".mnemos"
    memory.mkdir()
    (memory / "mnemos-agent.db").write_text("the agent's memories")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    asked = tmp_path / "asked.txt"
    for tool in ("claude", "codex"):
        script = bin_dir / tool
        script.write_text(f'#!/bin/sh\necho "{tool} $*" >> "{asked}"\n')
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin")
    # No scheduler is touched here; the jobs' removal is its own test below.
    monkeypatch.setattr(cli, "_blueprint", lambda args: {"backend": "unsupported"})
    return {"config": config, "codex": codex, "desktop": desktop, "memory": memory, "asked": asked}


def _files(paths: dict) -> dict:
    return {
        "settings": (paths["config"] / "settings.json").read_text(),
        "codex": (paths["codex"] / "hooks.json").read_text(),
        "desktop": paths["desktop"].read_text(),
    }


@pytest.mark.skipif(os.name == "nt", reason="the fake claude and codex are shell scripts")
def test_without_write_it_says_what_it_would_remove_and_changes_nothing(setup_done, capsys):
    before = _files(setup_done)

    assert cli.main(["uninstall"]) == 0

    said = capsys.readouterr().out
    assert "Would remove:" in said
    assert "Claude Code: 2 Mnemos hooks in" in said
    assert "Codex: 1 Mnemos hook in" in said
    assert "Claude Desktop: the mnemos server in" in said
    assert "would run: claude mcp remove --scope user mnemos" in said
    assert "Nothing was removed. To take Mnemos out of one agent, name it" in said
    assert "mnemos uninstall --all --write" in said
    assert _files(setup_done) == before
    assert not setup_done["asked"].exists()


@pytest.mark.skipif(os.name == "nt", reason="the fake claude and codex are shell scripts")
def test_with_write_only_mnemos_goes_and_the_memories_stay(setup_done, capsys):
    assert cli.main(["uninstall", "--all", "--write"]) == 0

    said = capsys.readouterr().out
    settings = json.loads((setup_done["config"] / "settings.json").read_text())
    assert settings["model"] == "opus"
    assert settings["hooks"] == {"SessionStart": [FOREIGN]}
    codex = json.loads((setup_done["codex"] / "hooks.json").read_text())
    assert codex["hooks"] == {"SessionStart": [FOREIGN]}
    desktop = json.loads(setup_done["desktop"].read_text())
    assert desktop["mcpServers"] == {"other": {"command": "/usr/local/bin/other-server"}}
    assert setup_done["asked"].read_text().splitlines() == [
        "claude mcp remove --scope user mnemos",
        "codex mcp remove mnemos",
    ]
    assert (setup_done["memory"] / "mnemos-agent.db").read_text() == "the agent's memories"
    assert f"The memories stay, in {setup_done['memory']}" in said


def test_a_settings_file_it_cannot_read_is_left_alone(setup_done, capsys):
    broken = setup_done["config"] / "settings.json"
    broken.write_text("{ not json")

    cli.main(["uninstall", "--all", "--write"])

    assert broken.read_text() == "{ not json"
    assert "left " in capsys.readouterr().err


def test_the_jobs_are_unscheduled_with_the_rest(setup_done, monkeypatch):
    removed = []
    monkeypatch.setattr(cli, "_blueprint", lambda args: {"backend": "launchd", "agent_id": "mnemos-agent"})
    monkeypatch.setattr(cli, "_daemon_uninstall", lambda blueprint, write: removed.append(write) or 0)

    cli.main(["uninstall", "--all", "--write"])

    assert removed == [True]


# ── One agent at a time ──


@pytest.mark.skipif(os.name == "nt", reason="the fake claude and codex are shell scripts")
def test_write_with_no_agent_and_no_all_removes_nothing(setup_done, capsys):
    before = _files(setup_done)

    assert cli.main(["uninstall", "--write"]) == 1

    err = capsys.readouterr().err
    assert "Nothing was removed" in err
    assert "mnemos uninstall codex --write" in err and "mnemos uninstall --all --write" in err
    assert _files(setup_done) == before
    assert not setup_done["asked"].exists()


@pytest.mark.skipif(os.name == "nt", reason="the fake claude and codex are shell scripts")
def test_one_agent_comes_out_and_every_other_stays(setup_done, monkeypatch, capsys):
    removed = []
    monkeypatch.setattr(cli, "_daemon_uninstall", lambda blueprint, write: removed.append(write) or 0)
    claude_before = (setup_done["config"] / "settings.json").read_text()
    desktop_before = setup_done["desktop"].read_text()

    assert cli.main(["uninstall", "codex"]) == 0
    said = capsys.readouterr().out
    assert "Codex: 1 Mnemos hook in" in said and "would run: codex mcp remove mnemos" in said
    assert "Claude Code" not in said and "Claude Desktop" not in said
    assert not setup_done["asked"].exists()

    assert cli.main(["uninstall", "codex", "--write"]) == 0
    said = capsys.readouterr().out
    codex = json.loads((setup_done["codex"] / "hooks.json").read_text())
    assert codex["hooks"] == {"SessionStart": [FOREIGN]}
    assert setup_done["asked"].read_text().splitlines() == ["codex mcp remove mnemos"]
    assert (setup_done["config"] / "settings.json").read_text() == claude_before
    assert setup_done["desktop"].read_text() == desktop_before
    # The jobs belong to a memory, which another agent may open: they stay.
    assert removed == []
    assert "Every other agent is left as it is" in said
    assert "Its memory stays" in said and "mnemos connect codex --write" in said
    assert (setup_done["memory"] / "mnemos-agent.db").read_text() == "the agent's memories"


@pytest.mark.skipif(os.name == "nt", reason="the fake claude and codex are shell scripts")
def test_claude_desktop_can_be_taken_out_alone(setup_done, capsys):
    settings_before = (setup_done["config"] / "settings.json").read_text()

    assert cli.main(["uninstall", "claude-desktop", "--write"]) == 0

    desktop = json.loads(setup_done["desktop"].read_text())
    assert desktop["mcpServers"] == {"other": {"command": "/usr/local/bin/other-server"}}
    assert (setup_done["config"] / "settings.json").read_text() == settings_before
    assert not setup_done["asked"].exists()


def test_an_unknown_agent_or_an_agent_with_all_is_refused(setup_done, capsys):
    before = _files(setup_done)
    assert cli.main(["uninstall", "cursor", "--write"]) == 1
    assert "I don't know an agent called 'cursor'" in capsys.readouterr().err
    assert cli.main(["uninstall", "codex", "--all", "--write"]) == 1
    assert "not both" in capsys.readouterr().err
    assert cli.main(["uninstall", "codex", "--profile", "work", "--write"]) == 1
    assert _files(setup_done) == before
    assert not setup_done["asked"].exists()


def _scheduled(os_scheduler, agent_id: str) -> dict:
    """Upkeep and the three quiet hours, scheduled on the fake launchd for one memory,
    as `mnemos hours` and `daemon install` leave them."""
    from mnemos.setup import scheduler

    blueprint = scheduler.plan(agent_id=agent_id, mnemos_command="mnemos", has_model=False,
                               backend="launchd")
    for entry in [*blueprint["entries"], *blueprint["hours"]]:
        entry["path"].parent.mkdir(parents=True, exist_ok=True)
        entry["path"].write_text("<plist/>")
        os_scheduler.loaded.add(entry["path"].stem)
    return {"upkeep": [e["path"] for e in blueprint["entries"]],
            "hours": [e["path"] for e in blueprint["hours"]]}


@pytest.mark.skipif(os.name == "nt", reason="the fake claude and codex are shell scripts")
def test_claude_codes_quiet_hours_go_with_it_and_nothing_else_does(setup_done, os_scheduler, monkeypatch,
                                                                    capsys):
    # The hours start Claude Code on the person's plan. Left behind, they kept doing it
    # after Mnemos had been taken out of Claude Code.
    from mnemos.setup import scheduler
    from mnemos.simple_scope import resolve_scope

    monkeypatch.setattr(scheduler, "detect_backend", lambda system=None: "launchd")
    own = resolve_scope().agent_id  # Claude Code's hooks name no memory: the default one
    claude_code = _scheduled(os_scheduler, own)
    other = _scheduled(os_scheduler, "nova")

    # Codex runs none of this memory's hours (Claude Code runs them): taking it out
    # leaves every job.
    assert cli.main(["uninstall", "codex", "--write"]) == 0
    assert all(p.exists() for p in [*claude_code["hours"], *claude_code["upkeep"], *other["hours"]])
    capsys.readouterr()

    assert cli.main(["uninstall", "claude-code"]) == 0
    said = capsys.readouterr().out
    assert f"Claude Code: its quiet hours for {own} (its own hour, our hour, the dream) in" in said
    assert all(p.exists() for p in claude_code["hours"]), "a preview takes nothing off"

    os_scheduler.calls.clear()
    assert cli.main(["uninstall", "claude-code", "--write"]) == 0
    said = capsys.readouterr().out
    assert "its quiet hours for" in said and "removed from this machine's scheduler" in said
    assert not any(p.exists() for p in claude_code["hours"])
    assert sorted(c[2] for c in os_scheduler.calls) == sorted(p.stem for p in claude_code["hours"])
    # The memory's upkeep stays (another agent may open it), and so do another memory's hours.
    assert all(p.exists() for p in [*claude_code["upkeep"], *other["upkeep"], *other["hours"]])
    assert "Upkeep for that memory stays scheduled" in said


@pytest.mark.skipif(os.name == "nt", reason="the fake claude and codex are shell scripts")
def test_a_dream_codex_runs_goes_with_codex_and_stays_with_claude_code(setup_done, os_scheduler,
                                                                       monkeypatch, capsys):
    # When a memory's hours run through Codex, its dream starts Codex on the person's
    # account: it is Codex's, not Claude Code's. Claude Code's hooks and Codex's both
    # name no memory here, so both open the default one.
    from mnemos.setup import scheduler, state
    from mnemos.simple_scope import resolve_scope

    monkeypatch.setattr(scheduler, "detect_backend", lambda system=None: "launchd")
    own = resolve_scope().agent_id
    jobs = _scheduled(os_scheduler, own)
    dream = next(p for p in jobs["hours"] if p.stem.endswith("hour-dream"))
    claudes = [p for p in jobs["hours"] if p != dream]
    state.record_hour_runner(own, "codex", "gpt-test")

    assert cli.main(["uninstall", "claude-code", "--write"]) == 0
    said = capsys.readouterr().out
    assert f"Claude Code: its quiet hours for {own} (its own hour, our hour) removed" in said
    assert not any(p.exists() for p in claudes)
    assert dream.exists(), "the dream runs Codex, not Claude Code"

    assert cli.main(["uninstall", "codex"]) == 0
    assert f"Codex: its quiet hours for {own} (the dream) in this machine's scheduler" in (
        capsys.readouterr().out)
    assert dream.exists(), "a preview takes nothing off"

    os_scheduler.calls.clear()
    assert cli.main(["uninstall", "codex", "--write"]) == 0
    said = capsys.readouterr().out
    assert f"Codex: its quiet hours for {own} (the dream) removed from this machine's scheduler" in said
    assert not dream.exists()
    assert [c[2] for c in os_scheduler.calls] == [dream.stem]
    # The memory's upkeep stays, and so does who runs its hours.
    assert all(p.exists() for p in jobs["upkeep"])
    assert state.hour_runner(own) == {"runner": "codex", "model": "gpt-test"}


@pytest.mark.skipif(os.name == "nt", reason="the fake claude and codex are shell scripts")
def test_all_takes_out_claude_codes_hours_when_its_memory_is_not_the_default(setup_done, os_scheduler,
                                                                              monkeypatch, capsys):
    from mnemos.setup import scheduler

    monkeypatch.setattr(scheduler, "detect_backend", lambda system=None: "launchd")
    settings = setup_done["config"] / "settings.json"
    settings.write_text(json.dumps({"hooks": {"SessionStart": [{"matcher": "*", "hooks": [{
        "type": "command", "timeout": 15,
        "command": "/opt/bin/mnemos hook session-start --agent-id claude-code"}]}]}}))
    claude_code = _scheduled(os_scheduler, "claude-code")

    assert cli.main(["uninstall", "--all", "--write"]) == 0
    assert "its quiet hours for claude-code" in capsys.readouterr().out
    assert not any(p.exists() for p in claude_code["hours"])
