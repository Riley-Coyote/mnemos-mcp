"""Fallbacks that kept working without a word now say what they fell back to.

- An unreadable ~/.mnemos/config.json was dropped (``resolve_scope``'s
  ``except Exception: config = {}``): every setting in it, the agent id and
  the store among them, was ignored, and nothing said so.
- `mnemos journal` and `mnemos notes` said "The journal is empty." when they
  had read a store that doesn't exist, or another agent's.
- `mnemos doctor` printed ``Agent: mnemos-agent`` the same whether someone
  chose that id or nobody set one.

Each still falls back as it did; now it says so.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mnemos import simple_scope
from mnemos.cli import main


@pytest.fixture
def broken_config(monkeypatch):
    path = Path.home() / ".mnemos" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"agent_id": "nova",')  # cut off mid-write
    monkeypatch.setattr(simple_scope, "_SAID_CONFIG_PROBLEM", False, raising=False)
    return path


class TestAnUnreadableConfig:
    def test_falls_back_and_says_so_once(self, broken_config, capsys):
        first = simple_scope.resolve_scope()
        second = simple_scope.resolve_scope()
        assert first.agent_id == second.agent_id == "mnemos-agent"
        err = capsys.readouterr().err
        assert err.count("can't be read") == 1, err
        assert str(broken_config) in err and "JSONDecodeError" in err

    def test_doctor_reports_it_with_the_error(self, broken_config, capsys):
        main(["doctor"])
        out = capsys.readouterr().out
        line = next(line for line in out.splitlines() if line.startswith("Config:"))
        assert str(broken_config) in line and "JSONDecodeError" in line
        assert "nothing in its config applies" in out

    def test_a_readable_config_says_nothing(self, monkeypatch, capsys):
        path = Path.home() / ".mnemos" / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"agent_id": "nova"}')
        monkeypatch.setattr(simple_scope, "_SAID_CONFIG_PROBLEM", False, raising=False)
        assert simple_scope.resolve_scope().agent_id == "nova"
        main(["doctor"])
        captured = capsys.readouterr()
        assert "can't be read" not in captured.err + captured.out
        assert "Agent:       nova\n" in captured.out  # set in the config: no "default"


class TestDoctorSaysTheAgentIsTheDefault:
    def test_nobody_set_one(self, capsys):
        from mnemos.simple_runtime import MnemosRuntime

        other = MnemosRuntime(db_path=str(Path.home() / ".mnemos" / "claude-code.db"), agent_id="claude-code")
        other.capture("a memory of another agent's")
        other.close()
        main(["doctor"])
        out = capsys.readouterr().out
        assert "Agent:       mnemos-agent (the default: no agent id was set" in out
        assert "other memories here: claude-code" in out

    def test_one_given_is_not_the_default(self, capsys):
        main(["--agent-id", "nova", "doctor"])
        assert "Agent:       nova\n" in capsys.readouterr().out

    def test_one_in_the_environment_is_not_the_default(self, monkeypatch, capsys):
        monkeypatch.setenv("MNEMOS_AGENT_ID", "nova")
        main(["doctor"])
        assert "Agent:       nova\n" in capsys.readouterr().out


class TestJournalAndNotesSayWhatTheyRead:
    def test_no_store_says_so_and_makes_none(self, capsys):
        db = Path.home() / ".mnemos" / "nova.db"
        assert main(["--agent-id", "nova", "journal"]) == 0
        assert main(["--agent-id", "nova", "notes"]) == 0
        journal, notes = capsys.readouterr().out.strip().splitlines()
        assert journal.startswith("The journal is empty: there's no memory at ")
        assert notes.startswith("No notes yet: there's no memory at ")
        for line in (journal, notes):
            assert str(db) in line and "nova" in line and "--agent-id" in line
        assert not db.exists()

    def test_an_empty_journal_names_whose_it_read(self, capsys):
        from mnemos.simple_runtime import MnemosRuntime

        db = Path.home() / ".mnemos" / "nova.db"
        runtime = MnemosRuntime(db_path=str(db), agent_id="nova")
        runtime.capture("a memory, and no journal")
        runtime.close()
        main(["--agent-id", "nova", "journal"])
        main(["--agent-id", "nova", "notes", "--unread"])
        journal, notes = capsys.readouterr().out.strip().splitlines()
        assert journal == f"The journal is empty (the agent nova, in {db})."
        assert notes == f"No unread notes (the agent nova, in {db})."
