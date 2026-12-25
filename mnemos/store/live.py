"""The live memories of one scope, as recall reads them on every question.

Recall and the cue ask the same things of every live memory each time: which
are live and in what state, what each one taught, whether its words are the
ones its vectors were cut from, how many of them hold a word. Worked out
afresh each time, that was most of a lookup: 300 to 500 ms on a store of 3,610
memories, more than the prompt hook can wait for with a judge to ask as well,
and growing with the memory.

``LiveMemories`` keeps the answers between questions, and never past a change:

- **Any write is noticed**, by this connection or by another process
  (``_generation``: SQLite's own counters, read before every use).
- **The store is then read again**, every live row of the scope. That is the
  cheap part (about 10 ms for those 3,610). What is kept for a memory is kept
  for the exact words it was worked out from, and worked out again when they
  differ. So a write that changed no memory here (the judge's own count, after
  each message) costs that read and nothing more, and there is no list of what
  counts as a change to keep right.
- **What a memory says is not kept**, only its lesson: whatever is shown is
  loaded from the store when it is shown. Nor are the vectors, which are read
  as they are scored: they would cost every open session tens of megabytes.
"""

from __future__ import annotations

import json
import sqlite3
import weakref
from collections.abc import Callable, Collection, Iterable
from typing import Any, NamedTuple

from ..core.placeholders import written_lesson
from .embedding_index import text_hash
from .fts import WordIndex

class _Kept(NamedTuple):
    """What was worked out from one memory's words. ``made_from`` is a hash of
    those words, so the words themselves needn't be held to compare them."""

    made_from: int
    digest: str
    lesson: str


class LiveMemories:
    """One scope's live memories (active and dormant), newest first, as one
    connection saw the store at one write generation. Get it from the store
    (``EngramStore.live_memories``) each time it is needed: that is where a
    change is noticed."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.generation: tuple[int, int] | None = None
        # Each memory's state, and those marked standing.
        self.states: dict[str, str] = {}
        self.standing: set[str] = set()
        # The lesson of each memory that has one (``written_lesson``).
        self.lessons: dict[str, str] = {}
        # How many of the memories hold a word, for the words asked about
        # (``fts.word_shares``), while no memory's words change.
        self.word_counts: dict[str, int] = {}
        self._kept: dict[str, _Kept] = {}
        self._lesson_words = WordIndex()
        # The full-text index's row for each, and the same as SQL is told them.
        self._id_of_row: dict[int, str] = {}
        self._rows_json = "[]"

    def __len__(self) -> int:
        return len(self.states)

    def digest(self, memory_id: str) -> str:
        """The hash of its words now, as its passages record theirs."""
        return self._kept[memory_id].digest

    @property
    def lesson_words(self) -> WordIndex:
        return self._lesson_words

    def update(self, rows: Iterable[tuple[Any, ...]], fts_rows: Iterable[tuple[int, str]]) -> None:
        """Take in the scope's live rows as they are now: ``(id, state,
        content, impact, impact_source, standing)``, newest first; and the
        full-text index's ``(rowid, id)`` pairs."""
        states: dict[str, str] = {}
        standing: set[str] = set()
        kept: dict[str, _Kept] = {}
        lessons: dict[str, str] = {}
        for memory_id, state, content, impact, source, marked in rows:
            made_from = hash((content, impact, source))
            entry = self._kept.get(memory_id)
            if entry is None or entry.made_from != made_from:
                entry = _Kept(
                    made_from, text_hash(content or ""), written_lesson(content, impact, source or ""),
                )
            states[memory_id] = state
            kept[memory_id] = entry
            if entry.lesson:
                lessons[memory_id] = entry.lesson
            if marked:
                standing.add(memory_id)
        id_of_row = {row: memory_id for row, memory_id in fts_rows if memory_id in states}

        if id_of_row != self._id_of_row or kept.keys() != self._kept.keys() or any(
            entry is not self._kept[memory_id] for memory_id, entry in kept.items()
        ):
            self.word_counts = {}
        for memory_id in self.lessons.keys() - lessons.keys():
            self._lesson_words.drop(memory_id)
        for memory_id, lesson in lessons.items():
            if self.lessons.get(memory_id) != lesson:
                self._lesson_words.put(memory_id, lesson)
        if self._lesson_words.worn:
            self._lesson_words = WordIndex(lessons)
        if id_of_row != self._id_of_row:
            self._rows_json = json.dumps(list(id_of_row))
        self.states, self.standing, self.lessons = states, standing, lessons
        self._kept, self._id_of_row = kept, id_of_row

    def matching(self, query: str, among: Collection[str] | None = None) -> list[tuple[str, float]]:
        """The live memories (those ``among`` these only, when given) that
        match the full-text ``query``, best first: ``(id, rank)``, where rank
        is FTS5's bm25 rank (lower is better), the same number
        ``search_fts_ranked`` gives. One pass over the index for every state,
        and only memories that can be returned are ranked: ranking is most of
        what a long message costs."""
        rows = self._rows_json if among is None else json.dumps(
            [row for row, memory_id in self._id_of_row.items() if memory_id in among]
        )
        # The + keeps SQLite from asking the index about one row at a time.
        found = self.conn.execute(
            "SELECT rowid, rank FROM engrams_fts WHERE engrams_fts MATCH ? "
            "AND +rowid IN (SELECT value FROM json_each(?))",
            (query, rows),
        ).fetchall()
        return sorted(
            ((self._id_of_row[row], rank) for row, rank in found), key=lambda item: item[1],
        )

    def count_holding(self, word: str) -> int:
        """How many of the memories hold ``word`` (lower-cased), in their
        words as the full-text index matches it or in their lesson, each
        once."""
        count = self.word_counts.get(word)
        if count is None:
            phrase = '"' + word.replace('"', '""') + '"'
            holding = {
                self._id_of_row[row[0]] for row in self.conn.execute(
                    "SELECT rowid FROM engrams_fts WHERE engrams_fts MATCH ?", (phrase,),
                ) if row[0] in self._id_of_row
            }
            holding.update(memory_id for memory_id, _, _ in self._lesson_words.holding(word))
            count = self.word_counts[word] = len(holding)
        return count


def _generation(conn: sqlite3.Connection) -> tuple[int, int]:
    """Changes whenever anything is written to the file: by this connection
    (``total_changes``) or by any other one, another process's included
    (``PRAGMA data_version``)."""
    return conn.execute("PRAGMA data_version").fetchone()[0], conn.total_changes


# Per store (held weakly, so it goes with the store) and scope.
_KEPT: weakref.WeakKeyDictionary[Any, dict[Any, LiveMemories]] = weakref.WeakKeyDictionary()


def live_memories(
    store: Any, scope: Any,
    read: Callable[[sqlite3.Connection, Any], tuple[Iterable[tuple[Any, ...]], Iterable[tuple[int, str]]]],
) -> LiveMemories:
    """``store``'s live memories in ``scope`` now: what was kept, while nothing
    has been written since, else what ``read`` gives, taken in
    (``LiveMemories.update``)."""
    conn = store._get_conn()
    # Read before the rows: a write between the two makes the rows newer than
    # this says, and they are read again next time.
    generation = _generation(conn)
    if conn.in_transaction:
        # What this transaction wrote may still be rolled back, and nothing
        # would say so: seen here, and never kept.
        fresh = LiveMemories(conn)
        fresh.update(*read(conn, scope))
        return fresh
    kept = _KEPT.setdefault(store, {})
    live = kept.get(scope)
    if live is not None and live.conn is conn and live.generation == generation:
        return live
    rows, fts_rows = read(conn, scope)
    # Out of reach while it changes: one left half-changed is never used.
    live = kept.pop(scope, None)
    if live is None or live.conn is not conn:
        live = LiveMemories(conn)
    live.update(rows, fts_rows)
    live.generation = generation
    kept[scope] = live
    return live
