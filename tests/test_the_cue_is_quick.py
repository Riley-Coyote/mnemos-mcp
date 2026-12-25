"""The cue finds its memories in time.

On the maintainer's machine 189 of a week's 293 messages came back with
nothing, and the check-up said the session had no answerer and to restart it.
The answerers were up. Finding the memories took them 300 to 1,300 ms on a
store of 3,610, with the outside judge still to ask inside the hook's 0.65 s.
(What the check-up says about it now: ``test_the_cue_says_why``.)

Most of that time worked out, on every message, what only a write can change.
Now it is kept until something is written (``mnemos.store.live``), so what has
to hold is here too: a write by any process is seen by the very next message,
and what comes back is what working it all out afresh would give.
"""

from __future__ import annotations

import importlib.util
import os
import random
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from mnemos.store import fts
from mnemos.store.embedding_index import EmbeddingIndex
from mnemos.store.sqlite_store import EngramStore, ReadOnlyEngramStore
from tests.test_the_cue import (  # noqa: F401  (meaning and home are fixtures)
    MESSAGE,
    SCOPE,
    _SERVER,
    _answerer,
    _cue,
    _env,
    _gate_memories,
    _memory,
    _store,
    cue,
    cue_memories,
    home,
    meaning,
)

# ── A change by another process is seen by the next message ──

_ANOTHER_PROCESS = _SERVER.split("from mnemos.cli import main")[0] + r'''
from mnemos.simple_runtime import MnemosRuntime
db, what, *rest = sys.argv[1:]
rt = MnemosRuntime(db_path=db, use_dedicated_model=False,
                   agent_id="nova", person_id="riley", project_scope="demo")
if what == "capture":
    rt.capture(rest[0], impact=rest[1], signed_as="claude-opus-5-5")
elif what == "correct":
    rt.correct_memory(rest[0], rest[1], person=False, signed_as="claude-opus-5-5")
elif what == "forget":
    rt.forget_memory(rest[0], person=False, signed_as="claude-opus-5-5")
elif what == "upkeep":
    # The last of a memory nobody came back to: what decay does to it.
    rt._ensure_init()
    engram = rt._store.get_engram(rest[0])
    engram.state = "archived"
    rt._store.save_engram(engram)
rt.close()
'''


def _elsewhere(db: Path, *what: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", _ANOTHER_PROCESS, str(db), *what],
        env=_env(Path(os.environ["HOME"])), capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0, done.stderr


def test_what_another_process_changes_the_next_message_sees(tmp_path, meaning, home):
    """One warm answerer, asked before and after each kind of change another
    process makes: a capture, a correction, a forget, and a memory the upkeep
    lets go. Each time it says what a lookup that never kept anything says,
    and a memory corrected or forgotten is gone at once."""
    found = _gate_memories()
    db = _store(tmp_path / "memory.db", *found.values())
    answerer = _answerer(db)

    def ask() -> dict[str, str]:
        reply = cue.ask_answerer(
            answerer.key, MESSAGE, environ={"CLAUDE_PID": str(os.getpid())}, answer_seconds=5,
        )
        assert reply is not None
        assert reply["lines"] == _cue(db), "not what a lookup from nothing gives"
        return {line["id"]: line["text"] for line in reply["lines"]}

    try:
        assert set(ask()) == set(ask()) == {found["worded"].id, found["near"].id}

        _elsewhere(db, "capture", "The keeper oiled the lamp.", "Oil the shutters before a storm.")
        lines = ask()
        assert "Oil the shutters before a storm." in lines.values(), lines

        _elsewhere(db, "correct", found["worded"].id, "The keeper met the beacon crew by the boat.")
        lines = ask()
        assert found["worded"].id not in lines, "the memory that was corrected"
        assert not any("met the ferry" in text for text in lines.values()), lines

        _elsewhere(db, "forget", found["near"].id)
        assert found["near"].id not in ask(), "a forgotten memory never shows"

        left = next(iter(ask()))
        _elsewhere(db, "upkeep", left)
        assert left not in ask(), "nor one the upkeep let go"
    finally:
        answerer.stop()


def test_a_change_not_committed_is_never_kept(tmp_path):
    """Seen inside the transaction that made it, gone with it when it is
    rolled back: SQLite's counters don't say a write was undone."""
    db = _store(tmp_path / "memory.db", _memory("The keeper trims the lamp."))
    store = EngramStore(str(db))
    late = _memory("The ferry was late.", impact="Leave by noon.", impact_source="agent")
    try:
        assert len(store.live_memories(**SCOPE)) == 1
        with pytest.raises(RuntimeError):
            with store.transaction():
                store.save_engram(late)
                assert store.live_memories(**SCOPE).lessons == {late.id: "Leave by noon."}
                raise RuntimeError("the capture failed")
        assert late.id not in store.live_memories(**SCOPE).states
        assert store.live_memories(**SCOPE).lessons == {}
    finally:
        store.close()


def test_a_write_in_the_middle_of_a_search_never_breaks_it(tmp_path, meaning, monkeypatch):
    """Another process saves a memory, with a lesson the question matches,
    while recall is between two of its steps. The search holds together: one
    moment of the memory, before the write or after it."""
    import mnemos.retrieval.reactive as reactive

    db = _indexed(tmp_path / "memory.db", _many(120))
    late = _memory("The ferry was late.", impact="Close the storm shutters tonight.", impact_source="agent")
    real, saved = reactive.common_words, []

    def meanwhile(*args, **kwargs):
        common = real(*args, **kwargs)
        if not saved:
            saved.append(late.id)
            _store(db, late)
            store.live_memories(**SCOPE)  # and something notices
        return common

    monkeypatch.setattr(reactive, "common_words", meanwhile)
    store = ReadOnlyEngramStore(str(db))
    index = EmbeddingIndex(db_path=str(db), read_only=True)
    try:
        found = reactive.ReactiveRetriever(store, embedding_index=index).retrieve(
            MESSAGE, reconsolidate_results=False, max_results=None, **SCOPE,
        )
    finally:
        index.close()
        store.close()
    assert saved and found


# ── A message costs what changed, not the whole memory ──


def _many(count: int) -> list:
    return [
        _memory(f"The keeper logged visit {n} to the lighthouse.", impact=f"Visit {n} taught patience.",
                impact_source="agent")
        for n in range(count)
    ]


def _indexed(db: Path, memories: list) -> Path:
    _store(db, *memories)
    store, index = EngramStore(str(db)), EmbeddingIndex(db_path=str(db))
    index.index_passages([(m.id, m.content) for m in memories], lessons=store.live_memory_lessons(**SCOPE))
    index.close()
    store.close()
    return db


def test_a_message_works_out_only_what_changed(tmp_path, meaning, monkeypatch):
    """With 400 memories, the first message reads what each one taught. The
    next reads none again, nor does one after a write that changed no memory
    (the judge's own count, after every message), and one correction costs
    one. The vectors are read once a message, not once for each question about
    them."""
    import mnemos.core.placeholders as placeholders

    memories = _many(400)
    db = _indexed(tmp_path / "memory.db", memories)
    asked: list[str] = []
    real = placeholders.written_lesson

    def counting(content, *args):
        asked.append(content)
        return real(content, *args)

    monkeypatch.setattr(placeholders, "written_lesson", counting)
    if importlib.util.find_spec("mnemos.store.live"):
        monkeypatch.setattr("mnemos.store.live.written_lesson", counting)
    store = ReadOnlyEngramStore(str(db))
    index = EmbeddingIndex(db_path=str(db), read_only=True)
    reads: list[str] = []
    index._get_conn().set_trace_callback(
        lambda sql: reads.append(sql) if "FROM passage_vectors" in sql else None
    )

    def message() -> tuple[int, int]:
        asked.clear()
        reads.clear()
        assert cue_memories(store, index, MESSAGE, **SCOPE)
        return len(asked), len(reads)

    writer = sqlite3.connect(str(db))
    try:
        shown = 2 * cue.CUE_POOL  # each one found is looked at twice, for its words and its line
        first, _ = message()
        assert first >= 400
        again, vectors = message()
        assert again <= shown, again
        assert vectors == 2, "every memory's once, then the few that were found"
        assert cue.keep_judged_calls(db, [("2026-12-24T12:00:00+00:00", "answered")])
        assert message()[0] <= shown
        writer.execute("UPDATE engrams SET impact = 'Knock first.' WHERE id = ?", (memories[7].id,))
        writer.commit()
        assert message()[0] <= shown + 1
        assert store.live_memories(**SCOPE).lessons[memories[7].id] == "Knock first."
    finally:
        writer.close()
        index.close()
        store.close()


# ── What is kept gives what working it out afresh gives ──


def test_one_pass_over_the_index_ranks_as_the_searches_it_replaced(tmp_path):
    """Active and dormant, with ties (the same words twice), other scopes and
    archived memories in the index beside them: the same memories, in the same
    order, at the same ranks."""
    words = ["keeper", "lamp", "ferry", "pier", "storm", "log"]
    pick = random.Random(5)
    memories = []
    for n in range(160):
        content = " ".join(pick.choices(words, k=pick.randint(2, 7)))
        memories.append(_memory(content, state=pick.choice(["active", "active", "dormant", "archived"])))
        memories.append(_memory(content))
        other = _memory(content)
        other.project_scope = "elsewhere"
        memories.append(other)
    store = EngramStore(str(tmp_path / "memory.db"))
    try:
        for memory in memories:
            store.save_engram(memory)
        live = store.live_memories(**SCOPE)
        for query in ('"keeper"', '"lamp" OR "storm"', '"log" OR "ferry" OR "absent"'):
            matches = live.matching(query)
            for state in ("active", "dormant"):
                before = store.search_fts_ranked(query, limit=500, state=state, **SCOPE)
                now = [found for found in matches if live.states[found[0]] == state]
                assert now == [(engram.id, rank) for engram, rank in before], (query, state)
            some = {memory.id for memory in memories[::5]}
            assert live.matching(query, some) == [found for found in matches if found[0] in some]
    finally:
        store.close()


def test_words_put_in_and_taken_out_rank_as_words_read_afresh():
    """A word index that followed 400 changes ranks as one built from what is
    left, ties and all."""
    words = ["keeper", "lamp", "ferry", "pier", "storm", "log", "tide"]
    pick = random.Random(11)
    texts: dict[str, str] = {}
    index = fts.WordIndex()
    for step in range(400):
        item = f"m{pick.randrange(60)}"
        if pick.random() < 0.3:
            texts.pop(item, None)
            index.drop(item)
        else:
            texts[item] = " ".join(pick.choices(words, k=pick.randint(0, 9)))
            index.put(item, texts[item])
        if step % 20 == 19:
            for cue_words in ("keeper storm", "the lamp by the pier", "tide absent"):
                for every in ((), {"m3", "m8"}):
                    asked = dict(terms=cue_words.split()[-1:], every_word_for=every)
                    assert fts.rank_by_words(cue_words, texts, index=index, **asked) == \
                        fts.rank_by_words(cue_words, texts, **asked)
    assert index.worn, "it was put through enough to be built again"
