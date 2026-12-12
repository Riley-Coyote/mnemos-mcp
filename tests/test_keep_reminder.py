"""The keep reminder: Claude Code's Stop hook asks, once, when nothing was kept.

The hooks only brought memory in. What a session left depended on the agent
remembering to keep it, and a working session often ended with nothing kept.
`mnemos hook stop` asks once a session, when the session did real work and
kept nothing (``mnemos.stop``).

These run the command as Claude Code does: a payload on stdin, a transcript
on disk, a store in a home of the test's own, and what it prints read as
Claude Code reads it.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mnemos import stop

SESSION = "0a1b2c3d-1111-4222-8333-444455556666"


def _store(home: Path) -> Path:
    from mnemos.simple_runtime import MnemosRuntime

    db = home / ".mnemos" / "claude-code.db"
    runtime = MnemosRuntime(db_path=str(db), agent_id="claude-code")
    runtime.capture("an older memory, kept in another session")
    runtime.close()
    return db


def _transcript(path: Path, *, tools: int = 12, person: int = 1, extra: list[dict] | None = None) -> Path:
    lines: list[dict] = []
    for i in range(person):
        lines.append({"type": "user", "message": {"role": "user", "content": f"please fix the build, step {i}"}})
    for i in range(tools):
        lines.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": "make"}},
        ]}})
        lines.append({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "content": "ok"},
        ]}})
    lines.extend(extra or [])
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    return path


def _payload(transcript: Path, **more) -> dict:
    return {
        "session_id": SESSION, "transcript_path": str(transcript), "cwd": "/tmp",
        "hook_event_name": "Stop", "stop_hook_active": False, **more,
    }


def _run(payload, monkeypatch, capsys, *, agent: str = "claude-code") -> str:
    from mnemos.cli import main

    raw = payload if isinstance(payload, str) else json.dumps(payload)
    monkeypatch.setattr(sys, "stdin", _Stdin(raw))
    assert main(["--agent-id", agent, "hook", "stop"]) == 0
    return capsys.readouterr().out


class _Stdin(io.StringIO):
    """A stdin with a real descriptor, as the hook's bounded reader needs."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self._r, w = os.pipe()
        os.write(w, text.encode())
        os.close(w)

    def fileno(self) -> int:
        return self._r


def _reminder(out: str) -> str:
    said = json.loads(out)["hookSpecificOutput"]
    assert said["hookEventName"] == "Stop"
    return said["additionalContext"]


@pytest.fixture
def home():
    return Path.home()


class TestItAsksOnce:
    def test_real_work_and_nothing_kept(self, home, tmp_path, monkeypatch, capsys):
        _store(home)
        transcript = _transcript(tmp_path / "t.jsonl")
        first = _run(_payload(transcript), monkeypatch, capsys)
        assert _reminder(first) == stop.REMINDER
        assert "no need to say so" in stop.REMINDER
        # Once a session: the next stop, and every one after, says nothing.
        assert _run(_payload(transcript), monkeypatch, capsys) == ""
        assert _run(_payload(transcript), monkeypatch, capsys) == ""

    def test_stop_hook_active_never_asks(self, home, tmp_path, monkeypatch, capsys):
        _store(home)
        transcript = _transcript(tmp_path / "t.jsonl")
        assert _run(_payload(transcript, stop_hook_active=True), monkeypatch, capsys) == ""
        # And it wasn't spent: the next ordinary stop asks.
        assert _reminder(_run(_payload(transcript), monkeypatch, capsys))

    def test_waits_while_background_work_runs(self, home, tmp_path, monkeypatch, capsys):
        _store(home)
        transcript = _transcript(tmp_path / "t.jsonl")
        busy = _payload(transcript, background_tasks=[{"id": "x", "type": "shell", "status": "running"}])
        assert _run(busy, monkeypatch, capsys) == ""
        assert _reminder(_run(_payload(transcript), monkeypatch, capsys))


class TestNothingWhenItShouldnt:
    def test_no_one_is_there(self, home, tmp_path, monkeypatch, capsys):
        """A scripted run (`claude -p`, where Claude Code sets
        CLAUDE_CODE_SESSION_ATTENDED=0) would take the reminder's turn for its
        answer. Asking nothing there spends nothing: a session someone is
        there for still asks."""
        _store(home)
        transcript = _transcript(tmp_path / "t.jsonl")
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ATTENDED", "0")
        monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "sdk-cli")
        assert _run(_payload(transcript), monkeypatch, capsys) == ""
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ATTENDED", "1")
        assert _reminder(_run(_payload(transcript), monkeypatch, capsys))

    @pytest.mark.parametrize("entrypoint, asks", [
        ("sdk-cli", False), ("sdk-py", False), ("sdk-ts", False),
        ("cli", True), ("claude-desktop", True), ("", True),
    ])
    def test_where_claude_code_doesnt_say(self, entrypoint, asks, home, tmp_path, monkeypatch, capsys):
        """A Claude Code that doesn't set CLAUDE_CODE_SESSION_ATTENDED: an SDK
        entrypoint means a program is driving it."""
        _store(home)
        transcript = _transcript(tmp_path / "t.jsonl")
        monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", entrypoint)
        out = _run(_payload(transcript), monkeypatch, capsys)
        assert bool(out) is asks
    def test_a_short_session(self, home, tmp_path, monkeypatch, capsys):
        _store(home)
        transcript = _transcript(tmp_path / "t.jsonl", tools=3, person=2)
        assert _run(_payload(transcript), monkeypatch, capsys) == ""

    def test_a_long_conversation_counts_as_work(self, home, tmp_path, monkeypatch, capsys):
        _store(home)
        transcript = _transcript(tmp_path / "t.jsonl", tools=0, person=stop.MIN_PERSON_TURNS)
        assert _reminder(_run(_payload(transcript), monkeypatch, capsys))

    def test_kept_through_the_server(self, home, tmp_path, monkeypatch, capsys):
        """The real link: a capture made by a process Claude Code started
        (its MCP server, which it gives CLAUDE_CODE_SESSION_ID), read by the
        hook, which Claude Code gives the same id as ``session_id``."""
        db = _store(home)
        code = (
            "from mnemos.simple_runtime import MnemosRuntime\n"
            f"r = MnemosRuntime(db_path={str(db)!r}, agent_id='claude-code')\n"
            "r.capture('the build needs node 22')\n"
            "r.close()\n"
        )
        env = {**os.environ, "CLAUDE_CODE_SESSION_ID": SESSION, "HOME": str(home)}
        subprocess.run([sys.executable, "-c", code], check=True, env=env)
        transcript = _transcript(tmp_path / "t.jsonl")
        assert _run(_payload(transcript), monkeypatch, capsys) == ""

    def test_a_handoff_counts(self, home, tmp_path, monkeypatch, capsys):
        db = _store(home)
        from mnemos.simple_runtime import MnemosRuntime

        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SESSION)
        runtime = MnemosRuntime(db_path=str(db), agent_id="claude-code")
        runtime.handoff("Fixed the build; next, the release notes.")
        runtime.close()
        monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
        assert _run(_payload(_transcript(tmp_path / "t.jsonl")), monkeypatch, capsys) == ""

    def test_kept_in_the_transcript(self, home, tmp_path, monkeypatch, capsys):
        """A shared capture carries no session; a call to a keeping tool in
        the transcript counts all the same."""
        _store(home)
        kept = {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "m", "name": "mcp__mnemos__mnemos_capture", "input": {"shared": True}},
        ]}}
        transcript = _transcript(tmp_path / "t.jsonl", extra=[kept])
        assert _run(_payload(transcript), monkeypatch, capsys) == ""

    def test_mnemos_reads_are_not_work(self, home, tmp_path, monkeypatch, capsys):
        _store(home)
        reads = [{"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": f"r{i}", "name": "mcp__mnemos__mnemos_recall", "input": {}},
        ]}} for i in range(20)]
        transcript = _transcript(tmp_path / "t.jsonl", tools=0, extra=reads)
        assert _run(_payload(transcript), monkeypatch, capsys) == ""

    def test_a_subagents_lines_are_not_the_sessions(self, home, tmp_path, monkeypatch, capsys):
        _store(home)
        side = [{"type": "assistant", "isSidechain": True, "message": {"content": [
            {"type": "tool_use", "id": f"s{i}", "name": "Bash", "input": {}},
        ]}} for i in range(20)]
        transcript = _transcript(tmp_path / "t.jsonl", tools=0, extra=side)
        assert _run(_payload(transcript), monkeypatch, capsys) == ""

    def test_no_store_is_never_made(self, home, tmp_path, monkeypatch, capsys):
        transcript = _transcript(tmp_path / "t.jsonl")
        assert _run(_payload(transcript), monkeypatch, capsys, agent="nobody") == ""
        assert not (home / ".mnemos" / "nobody.db").exists()

    @pytest.mark.parametrize("payload", ["", "not json", "[1, 2]", json.dumps({"hook_event_name": "Stop"})])
    def test_any_payload_is_silent_and_zero(self, home, payload, monkeypatch, capsys):
        _store(home)
        assert _run(payload, monkeypatch, capsys) == ""

    def test_a_missing_transcript(self, home, tmp_path, monkeypatch, capsys):
        _store(home)
        assert _run(_payload(tmp_path / "gone.jsonl"), monkeypatch, capsys) == ""

    def test_the_store_is_left_as_it_was(self, home, tmp_path, monkeypatch, capsys):
        db = _store(home)
        before = db.read_bytes()
        _run(_payload(_transcript(tmp_path / "t.jsonl")), monkeypatch, capsys)
        assert db.read_bytes() == before

    def test_out_of_time_is_silent(self, home, tmp_path):
        db = _store(home)
        payload = _payload(_transcript(tmp_path / "t.jsonl"))
        said = stop.stop_hook(
            payload, db_path=str(db), agent_id="claude-code", person_id="user",
            project_scope="global", deadline=0.0,
        )
        assert said == ""


class TestInstalled:
    def _hooks(self, home: Path) -> dict:
        return json.loads((home / ".claude" / "settings.json").read_text())["hooks"]

    def test_with_the_other_hooks(self, home, monkeypatch, capsys):
        from mnemos.cli import main

        assert main(["hooks", "install", "claude-code", "--write", "--no-upkeep"]) == 0
        out = capsys.readouterr().out
        hooks = self._hooks(home)
        command = hooks["Stop"][0]["hooks"][0]["command"]
        assert " hook stop" in command and command.endswith("|| true")
        assert "nothing is kept unless the agent keeps it" in out
        assert "--no-stop" in out

    def test_opted_out_and_taken_out(self, home, monkeypatch, capsys):
        from mnemos.cli import main

        main(["hooks", "install", "claude-code", "--write", "--no-upkeep"])
        settings = home / ".claude" / "settings.json"
        data = json.loads(settings.read_text())
        theirs = {"hooks": [{"type": "command", "command": "say done"}]}
        data["hooks"]["Stop"].append(theirs)
        settings.write_text(json.dumps(data))
        assert main(["hooks", "install", "claude-code", "--write", "--no-upkeep", "--no-stop"]) == 0
        assert "the keep reminder" in capsys.readouterr().out
        assert self._hooks(home)["Stop"] == [theirs]

    def test_codex_gets_none(self, home, monkeypatch, capsys, tmp_path):
        from mnemos.cli import main

        monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
        main(["hooks", "install", "codex", "--write", "--no-upkeep", "--settings", str(tmp_path / "codex.json")])
        assert "Stop" not in json.loads((tmp_path / "codex.json").read_text())["hooks"]

    def test_uninstall_takes_it_out(self, home, monkeypatch, capsys):
        from mnemos import cli

        cli.main(["hooks", "install", "claude-code", "--write", "--no-upkeep"])
        count, problem = cli._without_mnemos_hooks(home / ".claude" / "settings.json", write=True)
        assert (count, problem) == (3, "")
        assert "Stop" not in self._hooks(home)

    def test_connect_counts_and_adds_it(self, home, monkeypatch, capsys):
        from mnemos import cli
        from mnemos.setup import connect as cn
        from mnemos.setup import harnesses as hs
        from mnemos.simple_scope import resolve_scope

        scope = resolve_scope(agent_id="claude-code")
        # The wake and the cue in, from before the keep reminder.
        cli.main(["--agent-id", "claude-code", "hooks", "install", "claude-code", "--write", "--no-upkeep", "--no-stop"])
        status = cn.status(hs.CLAUDE_CODE, scope.agent_id, scope.db_path)
        assert (status.wake, status.cue, status.keep) == ("set", "set", "missing")
        capsys.readouterr()
        cli.main(["connect", "claude-code"])
        out = capsys.readouterr().out
        assert "a reminder to keep what's worth keeping" in out
        assert "add the wake, the cue and the keep reminder to Claude Code's hooks" in out
        cli.main(["--agent-id", "claude-code", "hooks", "install", "claude-code", "--write", "--no-upkeep"])
        assert cn.status(hs.CLAUDE_CODE, scope.agent_id, scope.db_path).keep == "set"
