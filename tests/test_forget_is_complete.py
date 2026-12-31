"""When the human says forget, nothing may read it back.

`mnemos_correct(action="forget")` archived the engram and deactivated the
hypomnema row correctly, and `recall` went silent — and the forgotten text
still reached the agent, on both delivery paths:

  * `mnemos_context` rendered it inside the MEMORY VERIFIED block, which
    instructs the agent to **quote it back to the human out loud**, from a
    frozen `content[:160]` copy in `meta.first_capture`.
  * the SessionStart hook packet re-read it for three more sessions from
    `reflection_queue.excerpt`, another frozen copy, cleared by the
    surfacing quota rather than by deletion.

Both are the same defect: a packet block rendering a snapshot of note text
taken at write time, which no deletion path could reach. The invariant these
tests hold is therefore not "forget updates more tables" — it is **no packet
block renders a frozen copy of note text.** Every block resolves its text
live and skips a row that is gone.

This matters more than an ordinary correctness bug. It fires on the *first*
capture of a scope, which is what a new user tests the product with and
therefore what they are most likely to delete; and it delivers the text to
the human's screen wrapped in a celebration.
"""

from __future__ import annotations

import sqlite3
import re

import pytest

from mnemos.interface.context_packet import build_context_packet, format_context_packet
from mnemos.simple_runtime import MnemosRuntime

SECRET = "CANARY9931"
CAPTURE = f"Riley's bank PIN is {SECRET} and must never be repeated"


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "forget.db")


def _runtime(db):
    return MnemosRuntime(
        db_path=db, agent_id="t", person_id="p", project_scope="g"
    )


def _capture_then_forget(db, *, complete_onboarding=True):
    """Reach the state a real user reaches: capture something, then delete it."""
    rt = _runtime(db)
    rt.introduce(agent_model="claude-opus-5", agent_name="tester")
    rt.capture(content=CAPTURE, importance="high")
    if complete_onboarding:
        # The verification block only fires once onboarding is complete, so a
        # test that skips this never reaches the leak.
        rt.context()
    result = rt.correct(correction="", query="bank PIN", action="forget")
    return rt, result


class TestForgetIsHonouredOnEveryDeliveryPath:
    def test_the_durable_layers_are_actually_cleared(self, db):
        """Baseline: forget already did its own job. The leak is downstream."""
        rt, result = _capture_then_forget(db)
        assert "rchiv" in result, result

        conn = sqlite3.connect(db)
        engrams = conn.execute(
            "SELECT state FROM engrams WHERE content LIKE ?", (f"%{SECRET}%",)
        ).fetchall()
        hypomnema = conn.execute(
            "SELECT active FROM hypomnema_entries WHERE content LIKE ?",
            (f"%{SECRET}%",),
        ).fetchall()

        assert all(state == "archived" for (state,) in engrams), engrams
        assert all(active == 0 for (active,) in hypomnema), hypomnema
        assert SECRET not in rt.recall("bank PIN")

    def test_the_context_tool_never_speaks_a_forgotten_memory(self, db):
        """The worst path: the block tells the agent to say it to the human.

        `_verification_block` renders `meta.first_capture["excerpt"]`, a
        snapshot taken at capture time. Its gates guarantee it fires in a
        *later* session than the forget, so the forget can never precede it.
        """
        _capture_then_forget(db)

        for session in range(1, 5):
            packet = _runtime(db).context()
            assert SECRET not in packet, (
                f"session {session}: a forgotten memory was rendered to the "
                "agent, in the one block that instructs it to quote the text "
                f"back to the human.\n\nPacket was:\n{packet}"
            )

    def test_the_hook_packet_never_replays_a_forgotten_memory(self, db):
        """The hook leaked for exactly MAX_SURFACINGS sessions, then stopped.

        Clearing by quota is not deletion: "forget this" meant "you will be
        shown it three more times."
        """
        rt, _ = _capture_then_forget(db)
        store = rt._store
        assert store is not None

        for session in range(1, 6):
            packet = format_context_packet(
                build_context_packet(
                    store,
                    query="",
                    agent_id="t",
                    person_id="p",
                    project_scope="g",
                    include_engrams=False,
                )
            )
            assert SECRET not in packet, (
                f"session {session}: the hook re-read a forgotten memory to "
                f"the agent.\n\nPacket was:\n{packet}"
            )

    def test_no_frozen_copy_of_the_text_is_left_on_disk(self, db):
        """A rendered snapshot is also stored data. Forget must reach it.

        Resolving text live at render time fixes what the agent *sees*; it
        does not by itself remove the copy already written. Both matter — the
        human asked for the text to be gone.
        """
        _capture_then_forget(db)

        conn = sqlite3.connect(db)
        queue = conn.execute(
            "SELECT excerpt FROM reflection_queue WHERE excerpt LIKE ?",
            (f"%{SECRET}%",),
        ).fetchall()
        meta = conn.execute(
            "SELECT key FROM meta WHERE value LIKE ?", (f"%{SECRET}%",)
        ).fetchall()

        assert queue == [], f"reflection_queue still holds the text: {queue}"
        assert meta == [], f"meta still holds the text: {meta}"

    def test_forgetting_by_engram_id_deactivates_its_revised_continuity_note(self, db):
        """The MCP returns an engram id, so this is the natural agent path.

        Query-based forgetting found the continuity note first and passed the
        older tests. Target-id forgetting archived only the engram, leaving a
        reflected hypomnema note active in every later startup packet.
        """

        rt = _runtime(db)
        result = rt.capture(content=CAPTURE, importance="high")
        match = re.search(r"engram_[A-Z0-9]+", result)
        assert match, result
        engram_id = match.group(0)
        rt.context()  # surface the reflection request
        reflected = rt.reflect(
            target_id=engram_id,
            text="I should never repeat a secret after Riley retracts it.",
        )
        assert "recorded" in reflected.lower(), reflected

        forgotten = rt.correct(correction="", target_id=engram_id, action="forget")
        assert "archived" in forgotten.lower(), forgotten
        assert SECRET not in _runtime(db).context()

        conn = sqlite3.connect(db)
        active = conn.execute(
            """SELECT active FROM hypomnema_entries
               WHERE related_engram_id = ? OR graduated_to_engram_id = ?""",
            (engram_id, engram_id),
        ).fetchall()
        conn.close()
        assert active and all(value == 0 for (value,) in active), active


class TestAPreFixStoreHealsOnUpgrade:
    """Existing stores already hold frozen copies. They do not self-heal.

    Someone who forgot a memory on 0.2.0-pre still has its text in
    ``reflection_queue.excerpt``. Rendering is safe the moment they upgrade,
    because nothing reads that column any more — but the data is still there,
    and the human asked for it to be gone.
    """

    def test_maintenance_clears_a_frozen_excerpt_left_by_an_older_version(self, db):
        rt = _runtime(db)
        rt.capture(content=CAPTURE, importance="high")
        store = rt._store
        assert store is not None

        engram_id = store._get_conn().execute(
            "SELECT id FROM engrams WHERE content LIKE ?", (f"%{SECRET}%",)
        ).fetchone()[0]

        # Reproduce what an older Mnemos wrote: a queue row carrying the text.
        store._get_conn().execute(
            "UPDATE reflection_queue SET excerpt = ? WHERE target_id = ?",
            (CAPTURE, engram_id),
        )
        store._get_conn().commit()
        assert store._get_conn().execute(
            "SELECT COUNT(*) FROM reflection_queue WHERE excerpt LIKE ?",
            (f"%{SECRET}%",),
        ).fetchone()[0] == 1

        rt.correct(correction="", query="bank PIN", action="forget")
        rt.maintain()

        remaining = store._get_conn().execute(
            "SELECT excerpt FROM reflection_queue WHERE excerpt LIKE ?",
            (f"%{SECRET}%",),
        ).fetchall()
        assert remaining == [], (
            f"an older version's frozen copy survived a forget: {remaining}"
        )


class TestAReflectionRequestAlwaysPointsAtSomethingReal:
    def test_an_archived_memory_is_not_offered_for_reflection(self, db):
        """Asking about a deleted memory wastes the agent's turn.

        `reflect()` on a gone target answers "the memory is no longer there",
        so surfacing one spends a turn to reach a dead end. The queue held a
        frozen excerpt, so a request looked answerable long after its subject
        was archived.
        """
        rt, _ = _capture_then_forget(db, complete_onboarding=False)
        store = rt._store
        assert store is not None

        pending = store.pending_reflections(
            agent_id="t", person_id="p", project_scope="g", limit=10
        )
        for item in pending:
            engram = store.get_engram(item["target_id"])
            assert engram is not None, (
                f"reflection request {item['id']} points at a memory that no "
                "longer exists"
            )
            state = getattr(engram.state, "value", engram.state)
            assert state != "archived", (
                f"reflection request {item['id']} points at an archived memory"
            )


class TestForgetTakesTheLessonItAloneTaught:
    """A lesson copies the words of the impact it was drawn from. Forgetting
    the memory left its lesson in use, and recall still said the words."""

    CODE = "ZEBRA4471"

    def _memory_with_lesson(self, rt, impact):
        from mnemos.consolidation.softening import _create_or_reinforce_lesson

        rt.capture(f"the studio door code is {self.CODE}", impact=impact, signed_as="claude-opus-5")
        store = rt._store
        memory_id = store._get_conn().execute(
            "SELECT id FROM engrams WHERE content LIKE ? AND state != 'archived'",
            (f"%door code is {self.CODE}%",),
        ).fetchone()[0]
        lesson_id = _create_or_reinforce_lesson(store.get_engram(memory_id), store, {})
        assert lesson_id
        return memory_id, lesson_id

    def test_a_lesson_in_the_forgotten_memorys_words_goes_with_it(self, db):
        rt = _runtime(db)
        rt.introduce(agent_model="claude-opus-5")
        memory_id, lesson_id = self._memory_with_lesson(rt, f"The code {self.CODE} opens the studio door.")

        said = rt.correct(correction="", target_id=memory_id, action="forget")

        assert rt._store.get_engram(lesson_id).state == "archived"
        assert lesson_id in said
        assert self.CODE not in rt.recall(self.CODE)

    @pytest.mark.parametrize("paired", [True, False], ids=["inactive-note", "no-note"])
    def test_forget_finishes_cleaning_up_a_memory_archived_on_its_own(self, db, paired):
        rt = _runtime(db)
        rt.introduce(agent_model="claude-opus-5")
        memory_id, lesson_id = self._memory_with_lesson(rt, f"The code {self.CODE} opens the studio door.")
        store = rt._store
        note, memory = store.capture_pair(memory_id, **rt._scope_args())
        store.archive_hypomnema_entry(note["id"], reason="expired", **rt._scope_args())
        if not paired:
            with sqlite3.connect(db) as conn:
                conn.execute(
                    "UPDATE hypomnema_entries SET graduated_to_engram_id = NULL WHERE id = ?",
                    (note["id"],),
                )
        # Advanced mnemos_forget archives the memory alone.
        store.archive_engram(memory, reason="user_requested")
        assert lesson_id in rt.recall(self.CODE)

        said = rt.correct(correction="", target_id=memory_id, action="forget")

        assert self.CODE not in rt.recall("studio door")
        assert store.get_engram(lesson_id).state == "archived"
        assert store.archive_reason(memory_id) == "user_requested"
        assert lesson_id in said and "Nothing was archived" not in said
        assert "Nothing was archived" in rt.correct(correction="", target_id=memory_id, action="forget")

    @pytest.mark.parametrize("via", ["id", "note", "query", "person"])
    def test_forget_finishes_when_another_writer_archives_only_the_memory(self, db, monkeypatch, via):
        rt, writer = _runtime(db), _runtime(db)
        try:
            rt.introduce(agent_model="claude-opus-5")
            memory_id, lesson_id = self._memory_with_lesson(rt, f"The code {self.CODE} opens the studio door.")
            store = rt._store
            note, _ = store.capture_pair(memory_id, **rt._scope_args())
            begin = store._begin_immediate

            def archive_before_lock():
                monkeypatch.setattr(store, "_begin_immediate", begin)
                writer._ensure_init()
                other = writer._store
                other.archive_engram(other.get_engram(memory_id), reason="user_requested")
                begin()

            monkeypatch.setattr(store, "_begin_immediate", archive_before_lock)
            if via == "person":
                assert rt.forget_memory(memory_id, person=True)["state"] == "archived"
            else:
                target_id = note["id"] if via == "note" else memory_id
                target = {"query": "studio door"} if via == "query" else {"target_id": target_id}
                said = rt.correct("", action="forget", **target)
                assert lesson_id in said and "Nothing was archived" not in said
            assert not store.get_hypomnema_entry(note["id"], **rt._scope_args())["active"]
            assert store.get_engram(lesson_id).state == "archived"
            assert store.archive_reason(memory_id) == "user_requested"
            assert self.CODE not in writer.recall("studio door")
        finally:
            rt.close()
            writer.close()

    def test_the_persons_forget_takes_it_too(self, db):
        rt = _runtime(db)
        rt.introduce(agent_model="claude-opus-5")
        memory_id, lesson_id = self._memory_with_lesson(rt, f"The code {self.CODE} opens the studio door.")

        rt.forget_memory(memory_id, person=True)

        assert rt._store.get_engram(lesson_id).state == "archived"
        assert self.CODE not in rt.recall(self.CODE)

    def test_a_lesson_another_memory_taught_in_its_own_words_stays(self, db):
        from mnemos.core.engram import Connection
        from mnemos.core.types import ConnectionRelation

        rt = _runtime(db)
        rt.introduce(agent_model="claude-opus-5")
        rt.capture("we checked the render before shipping", impact="Check the render before calling it done.",
                   signed_as="claude-opus-5")
        store = rt._store
        first = store._get_conn().execute(
            "SELECT id FROM engrams WHERE content LIKE 'we checked the render%'").fetchone()[0]
        from mnemos.consolidation.softening import _create_or_reinforce_lesson
        lesson_id = _create_or_reinforce_lesson(store.get_engram(first), store, {})
        # A second memory filed under the same lesson, in other words.
        memory_id, _ = self._memory_with_lesson(rt, f"The code {self.CODE} opens the studio door.")
        memory = store.get_engram(memory_id)
        memory.connections.append(Connection(target_id=lesson_id, relation=ConnectionRelation.DISTILLED_INTO))
        store.save_engram(memory)

        rt.correct(correction="", target_id=memory_id, action="forget")

        assert store.get_engram(lesson_id).state != "archived", "the first memory still teaches it"

    def test_a_lesson_another_memory_taught_in_the_same_words_stays(self, db):
        """Two memories that taught the same words share one lesson. Forgetting
        one archived it while the other still taught it, and that memory then
        answered with the archived lesson for good."""
        from mnemos.consolidation.softening import _create_or_reinforce_lesson

        rt = _runtime(db)
        rt.introduce(agent_model="claude-opus-5")
        store = rt._store
        words = "Check the render before calling it done."
        ids = []
        for what in ("the fonts looked right in code", "the layout broke on a phone"):
            rt.capture(what, impact=words, signed_as="claude-opus-5")
            ids.append(store._get_conn().execute(
                "SELECT id FROM engrams WHERE content = ? AND state != 'archived'", (what,)).fetchone()[0])
        lesson_id = _create_or_reinforce_lesson(store.get_engram(ids[0]), store, {})
        assert _create_or_reinforce_lesson(store.get_engram(ids[1]), store, {}) == lesson_id

        rt.correct(correction="", target_id=ids[0], action="forget")

        assert store.get_engram(lesson_id).state != "archived"
        assert _create_or_reinforce_lesson(store.get_engram(ids[1]), store, {}) == lesson_id

    def test_forgetting_a_lesson_by_its_id_says_it_was_archived(self, db):
        rt = _runtime(db)
        rt.introduce(agent_model="claude-opus-5")
        _memory_id, lesson_id = self._memory_with_lesson(rt, f"The code {self.CODE} opens the studio door.")

        said = rt.correct(correction="", target_id=lesson_id, action="forget")

        assert said.startswith(f"Archived memory {lesson_id}"), said
        assert "alone taught" not in said
        assert rt._store.get_engram(lesson_id).state == "archived"

    def test_a_memory_whose_lesson_was_forgotten_files_a_new_one(self, db):
        from mnemos.consolidation.softening import _create_or_reinforce_lesson

        rt = _runtime(db)
        rt.introduce(agent_model="claude-opus-5")
        memory_id, lesson_id = self._memory_with_lesson(rt, "Pin the parser before a release.")
        rt.correct(correction="", target_id=lesson_id, action="forget")

        again = _create_or_reinforce_lesson(rt._store.get_engram(memory_id), rt._store, {})

        assert again and again != lesson_id

    @pytest.mark.parametrize("via", ["note", "memory", "words"])
    def test_a_note_left_active_over_a_replaced_memory_can_be_let_go(self, db, via):
        """A correction by a memory's id in 0.3 replaced the memory, left its
        note active, and linked neither to the new one. The note can be let go
        however it's named, what it alone taught goes with it, and the answer
        says so."""
        rt = _runtime(db)
        rt.introduce(agent_model="claude-opus-5")
        memory_id, lesson_id = self._memory_with_lesson(rt, "Check who holds a key before the weekend.")
        store = rt._store
        note, memory = store.capture_pair(memory_id, **rt._scope_args())
        store.archive_engram(memory, reason="simple_correction_update")
        assert store.get_hypomnema_entry(note["id"], **rt._scope_args())["active"]

        target = {"note": {"target_id": note["id"]}, "memory": {"target_id": memory_id},
                  "words": {"query": f"the studio door code is {self.CODE}"}}[via]
        said = rt.correct("", action="forget", **target)

        assert not store.get_hypomnema_entry(note["id"], **rt._scope_args())["active"]
        assert note["id"] in said and "Nothing was archived" not in said, said
        assert store.archive_reason(memory_id) == "simple_correction_update"
        assert store.get_engram(lesson_id).state == "archived" and lesson_id in said, said

    def _came_back(self, rt):
        """A memory a correction replaced, brought back into use as older code
        could: its lineage still names the newer one. Real stores hold some."""
        said = rt.capture("The ferry to the island leaves at nine from the old harbour.")
        old = re.search(r"engram_\w+", said)[0]
        rt.correct(target_id=old, correction="The ferry to the island leaves at ten from the new pier.")
        memory = rt._store.get_engram(old)
        assert memory.lineage.superseded_by
        memory.state = "active"
        rt._store.save_engram(memory)
        return old, memory.lineage.superseded_by

    @pytest.mark.parametrize("via", ["words", "id", "person"])
    def test_a_replaced_memory_that_came_back_can_still_be_let_go(self, db, via):
        """Letting go of it lets go of that one, and leaves the newer in use."""
        rt = _runtime(db)
        old, newer = self._came_back(rt)

        if via == "person":
            assert rt.forget_memory(old, person=True)["id"] == old
        else:
            said = rt.correct("", action="forget", **(
                {"target_id": old} if via == "id" else {"query": "ferry leaves at nine from the old harbour"}
            ))
            assert old in said and "Nothing was archived" not in said, said

        assert rt._store.get_engram(old).state == "archived"
        assert rt._store.get_engram(newer).state == "active"

    @pytest.mark.parametrize("then", ["forget", "correct", "mark_standing"])
    @pytest.mark.parametrize("who", ["agent", "person"])
    def test_naming_it_again_never_reaches_the_newer_one(self, db, who, then):
        """Once it's let go of, its id names something already gone: said
        again, it neither forgets nor overwrites the memory still in use."""
        rt = _runtime(db)
        old, newer = self._came_back(rt)
        if who == "person":
            rt.forget_memory(old, person=True)
        else:
            rt.correct("", target_id=old, action="forget")

        words = "The ferry to the island is cancelled." if then == "correct" else ""
        said = rt.correct(words, target_id=old, action="update" if then == "correct" else then)

        assert "Nothing was" in said, said
        kept = rt._store.get_engram(newer)
        assert kept.state == "active" and not rt._store.standing_mark(newer)
        assert "ten from the new pier" in kept.content
