"""Recall that matches words only says so where the agent will see it.

Without the embeddings extra, or with it and no `mnemos embeddings download`,
recall matches words only. `mnemos doctor` and mnemos_health said so; nothing
in ordinary use did. A user's agent kept "the copper kettle holds ZANZARITE",
asked for "a password concealed in kitchenware", got "No relevant continuity
found." and took it as nothing there (Nov 2026).

Now the wake says it in one line while meaning search is off, an empty recall
says it, and `mnemos connect` says it. Each test fixes the state it is about,
so the suite says the same with the extra installed (CI's meaning-search run)
and without it.
"""

from __future__ import annotations

import json
import sys
import types

import pytest

from mnemos.store import embedding_index as ei

KETTLE = "the copper kettle holds ZANZARITE"
KITCHENWARE = "a password concealed in kitchenware"


@pytest.fixture(autouse=True)
def _the_lines_on(monkeypatch):
    """The suite turns the lines off everywhere else (tests/conftest.py)."""
    monkeypatch.delenv("MNEMOS_WORDS_ONLY_NOTICE", raising=False)


@pytest.fixture
def not_installed(monkeypatch):
    """This process as one without the embeddings extra."""
    monkeypatch.setattr(ei, "_HAS_LOCAL", False)
    monkeypatch.setattr(ei, "_LOCAL_CHECKED", True)
    monkeypatch.setattr(
        ei, "_LOCAL_UNAVAILABLE", f"sentence-transformers is not installed ({ei._LOCAL_EXTRA_HINT})"
    )


@pytest.fixture
def hub_cache(tmp_path, monkeypatch):
    """A Hugging Face cache of the test's own, empty, as the Hub library would
    name it; returns the folder where the model's snapshot would go."""
    cache = tmp_path / "hf-hub"
    hub = types.ModuleType("huggingface_hub")
    hub.constants = types.SimpleNamespace(HF_HUB_CACHE=str(cache))
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    monkeypatch.delenv("SENTENCE_TRANSFORMERS_HOME", raising=False)
    return cache / f"models--sentence-transformers--{ei.LOCAL_MODEL}" / "snapshots"


def _runtime(tmp_path):
    from mnemos.simple_runtime import MnemosRuntime

    return MnemosRuntime(db_path=str(tmp_path / "kettle.db"), agent_id="demo")


class TestWhyMeaningIsOff:
    def test_the_extra_missing(self, not_installed):
        assert ei.meaning_off() == ei.MEANING_NOT_INSTALLED

    def test_the_package_not_found_without_importing_it(self, monkeypatch):
        import importlib.util

        monkeypatch.setattr(ei, "_HAS_LOCAL", False)
        monkeypatch.setattr(ei, "_LOCAL_CHECKED", False)
        finds = importlib.util.find_spec
        monkeypatch.setattr(
            importlib.util, "find_spec",
            lambda name, *a: None if name == "sentence_transformers" else finds(name, *a),
        )
        assert ei.meaning_off() == ei.MEANING_NOT_INSTALLED
        assert ei._LOCAL_CHECKED is False  # nothing was imported to find out

    def test_installed_but_never_downloaded(self, monkeypatch, hub_cache):
        monkeypatch.setattr(ei, "_HAS_LOCAL", True)
        assert ei.meaning_off() == ei.MEANING_NOT_DOWNLOADED

    def test_installed_and_downloaded_is_on(self, monkeypatch, hub_cache):
        monkeypatch.setattr(ei, "_HAS_LOCAL", True)
        snapshot = hub_cache / "abc123"
        snapshot.mkdir(parents=True)
        (snapshot / "config.json").write_text("{}")
        assert ei.meaning_off() == ""

    def test_a_cache_it_cannot_place_is_never_called_missing(self, monkeypatch, hub_cache):
        monkeypatch.setattr(ei, "_HAS_LOCAL", True)
        monkeypatch.setenv("SENTENCE_TRANSFORMERS_HOME", "/somewhere/else")
        assert ei.meaning_off() == ""

    def test_a_process_index_outranks_the_guess(self):
        off = types.SimpleNamespace(available=False, unavailable_reason=(
            "the local model all-MiniLM-L6-v2 failed to load from this machine (if it was "
            "never downloaded, run: mnemos embeddings download): OSError"
        ))
        assert ei.meaning_off(off) == ei.MEANING_NOT_DOWNLOADED
        broken = types.SimpleNamespace(available=False, unavailable_reason="installed but failed to import")
        assert ei.meaning_off(broken) == ei.MEANING_BROKEN
        on = types.SimpleNamespace(available=True, _embedder=object(), _verified=True)
        assert ei.meaning_off(on) == ""

    def test_it_never_raises(self, monkeypatch):
        monkeypatch.setattr(ei, "embedding_choice", lambda *a, **k: 1 / 0)
        assert ei.meaning_off() == ""


class TestTheWakeSaysIt:
    def test_mnemos_context_has_one_line(self, tmp_path, not_installed):
        runtime = _runtime(tmp_path)
        runtime.capture(KETTLE, importance="high")
        runtime.handoff("Working on the kettle study; next, the lid.")
        woke = runtime.context()
        runtime.close()
        lines = [line for line in woke.splitlines() if "matches words only" in line]
        assert len(lines) == 1, woke
        assert 'pip install "mnemos-continuity[embeddings]"' in lines[0]
        assert "mnemos embeddings download" in lines[0]

    def test_not_downloaded_names_only_the_download(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ei, "meaning_off", lambda index=None: ei.MEANING_NOT_DOWNLOADED)
        runtime = _runtime(tmp_path)
        runtime.handoff("Working on the kettle study; next, the lid.")
        woke = runtime.context()
        runtime.close()
        line = next(line for line in woke.splitlines() if "matches words only" in line)
        assert "mnemos embeddings download" in line and "pip install" not in line

    def test_nothing_while_meaning_is_on(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ei, "meaning_off", lambda index=None: "")
        runtime = _runtime(tmp_path)
        runtime.handoff("Working on the kettle study; next, the lid.")
        woke = runtime.context()
        runtime.close()
        assert "words only" not in woke

    def test_the_session_start_hook_carries_it(self, tmp_path, monkeypatch, capsys, not_installed):
        from mnemos.cli import main

        runtime = _runtime(tmp_path)
        runtime.handoff("Working on the kettle study; next, the lid.")
        runtime.close()
        monkeypatch.setattr(sys, "stdin", open("/dev/null"))
        assert main(["hook", "session-start", "--db-path", str(tmp_path / "kettle.db"), "--agent-id", "demo"]) == 0
        context = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
        assert "the kettle study" in context
        assert sum("matches words only" in line for line in context.splitlines()) == 1


class TestAnEmptyRecallSaysIt:
    def test_the_kettle(self, tmp_path, not_installed):
        runtime = _runtime(tmp_path)
        runtime.capture(KETTLE, importance="high")
        said = runtime.recall(KITCHENWARE)
        runtime.close()
        assert said.startswith("No relevant continuity found.")
        assert "only words were searched" in said
        assert "mnemos embeddings download" in said

    def test_a_recall_that_finds_adds_nothing(self, tmp_path, not_installed):
        runtime = _runtime(tmp_path)
        runtime.capture(KETTLE, importance="high")
        said = runtime.recall("copper kettle")
        runtime.close()
        assert "ZANZARITE" in said
        assert "only words were searched" not in said

    def test_nothing_while_meaning_is_on(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ei, "meaning_off", lambda index=None: "")
        runtime = _runtime(tmp_path)
        runtime.capture(KETTLE, importance="high")
        said = runtime.recall(KITCHENWARE)
        runtime.close()
        assert said == "No relevant continuity found."


def test_connect_says_it(tmp_path, monkeypatch, capsys, not_installed):
    from mnemos import cli
    from mnemos.cli import main
    from mnemos.setup import state

    monkeypatch.setattr(state, "mnemos_command", lambda: "/opt/mnemos/bin/mnemos")
    monkeypatch.setattr(cli, "_mnemos_command", lambda: "/opt/mnemos/bin/mnemos")
    main(["connect", "claude-code"])
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.startswith("Meaning search:")]
    assert lines == [
        'Meaning search: off here, so recall will match words only. To turn it on: '
        'pip install "mnemos-continuity[embeddings]", then mnemos embeddings download'
    ]


def test_the_line_fits_inside_the_packets_budget(tmp_path):
    """The line's room comes out of the packet's budget: a packet full to its
    budget with the line is no longer than one without."""
    from mnemos.interface import context_packet as cp
    from mnemos.interface.context_packet import build_context_packet, handoff_room
    from mnemos.store.sqlite_store import EngramStore

    from mnemos.core.belief import Belief

    _runtime(tmp_path).close()
    line = cp.words_only_wake_line(ei.MEANING_NOT_INSTALLED)
    budget = 300  # tokens: about 1,200 characters, well under what the store holds
    store = EngramStore(str(tmp_path / "kettle.db"))
    try:
        for n in range(20):
            store.save_belief(Belief(
                agent_id="demo", confidence=0.6, source="agent",
                content=f"Belief {n}: the harbour ledger is matched line by line, every summer.",
            ))
        scope = {"agent_id": "demo", "person_id": "user", "project_scope": "global"}
        plain = build_context_packet(store, token_budget=budget, mark_surfaced=False, **scope)
        footed = build_context_packet(
            store, token_budget=budget, mark_surfaced=False, footer=line, **scope,
        )
    finally:
        store.close()
    limit = cp._max_chars(budget) + handoff_room(plain)
    assert len(plain["prompt"]) > limit - 400, "premise: the packet fills its budget"
    assert footed["prompt"].endswith("\n\n" + line)
    assert len(footed["prompt"]) < limit
