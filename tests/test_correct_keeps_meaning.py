"""A correction keeps what the memory meant.

Every memory carries an impact: what it changed in how the agent understands
things, in the agent's own words. It is the part meant to survive when the
details fade, and softening turns it into a lesson. ``correct()`` retired the
memory and wrote its replacement with a placeholder impact, and
``mnemos_correct`` had no way to pass one, so the meaning went with the memory
it replaced, and no lesson could ever come from the replacement.

Seen through MnemosRuntime: "...six weeks, starting in March." captured with
"Spring changes shape: the draft has to be whole before she leaves.", then
corrected to five weeks. The replacement meant "Corrected continuity for
future interactions."

A correction usually fixes a detail, not the meaning. So the replacement keeps
the meaning unless the agent gives a new one, and the result says what was
kept, so the agent can notice a meaning that no longer holds. With nothing true
to carry, it means nothing yet: its impact stays empty, as a capture's does,
and the server's own words never go there (WP-R19).
"""

from __future__ import annotations

import re
import sqlite3
import sys

import anyio
import pytest

from mnemos.simple_runtime import MnemosRuntime, NothingChanged
from mnemos.mcp_compat import wire

ORIGINAL = "She got a writing residency in Lisbon: six weeks, starting in March."
CORRECTED = "She got a writing residency in Lisbon: five weeks, starting in March."
MEANING = "Spring changes shape: the draft has to be whole before she leaves."
NEW_MEANING = "Spring is still hers: the draft only has to be whole by April."
QUERY = "Lisbon residency"

# What the two correction paths wrote where a meaning goes, until WP-R19.
PLACEHOLDER = {
    "by-memory-id": "Correction to earlier continuity.",
    "by-query": "Corrected continuity for future interactions.",
}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "correct.db")


def _runtime(db):
    return MnemosRuntime(db_path=db, agent_id="t", person_id="p", project_scope="g")


@pytest.mark.parametrize("person", [True, False], ids=["person", "agent"])
def test_a_late_edit_cannot_follow_a_correction_into_a_forget(db, person, monkeypatch):
    rt = _runtime(db)
    try:
        saved = rt.capture(ORIGINAL, impact=MEANING)
        first = saved.split("Memory ID: ")[1].split()[0]
        old_note = saved.split("Continuity note ID: ")[1].split()[0]
        updated = rt.correct(CORRECTED, target_id=first)
        latest = re.search(r"captured correction (engram_\w+)", updated)[1]
        note = updated.split("Continuity note ID: ")[1].split()[0]
        rt.capture("The copper kettle is in the kitchen.")
        if person:
            rt.forget_memory(latest, person=True)
        else:
            rt.correct("", target_id=latest, action="forget")
    finally:
        rt.close()

    rt = _runtime(db)
    try:
        rt._ensure_init()

        def unexpected_prepare(**kwargs):
            pytest.fail("A withdrawn target reached the encoder")

        monkeypatch.setattr(rt._encoder, "prepare", unexpected_prepare)
        for target in (first, latest, old_note, note):
            reply = rt.correct("Late edit.", target_id=target, query="copper kettle", impact=NEW_MEANING)
            assert "no longer held" in reply
        assert _live(db, "copper kettle")
    finally:
        rt.close()


def _correction_with_lesson(rt):
    first = rt.capture(ORIGINAL).split("Memory ID: ")[1].split()[0]
    reply = rt.correct(CORRECTED, target_id=first, impact=NEW_MEANING)
    memory = re.search(r"captured correction (engram_\w+)", reply)[1]
    note = reply.split("Continuity note ID: ")[1].split()[0]
    lesson = re.search(r"lesson about the mistake: (engram_\w+)", reply)[1]
    return memory, note, lesson


def test_forget_cleans_up_a_live_note_when_only_its_memory_was_archived(db):
    rt = _runtime(db)
    try:
        memory, note, lesson = _correction_with_lesson(rt)
        # The advanced forget tool archives the memory on its own.
        rt._store.archive_engram(rt._store.get_engram(memory), reason="user_requested")
        rt.correct("", target_id=note, action="forget")
        assert not rt._store.get_hypomnema_entry(note, **rt._scope_args())["active"]
        assert rt._store.get_engram(lesson).state == "archived"
    finally:
        rt.close()


@pytest.mark.parametrize("via", ["person", "query", "faded", "faded-older"])
def test_forget_losing_to_an_edit_leaves_the_lesson_alone(db, monkeypatch, via):
    rt, other = _runtime(db), _runtime(db)
    try:
        current, _, lesson = _correction_with_lesson(rt)
        faded = via in ("faded", "faded-older")
        if faded:
            rt._store.archive_engram(rt._store.get_engram(current), reason="decay_below_threshold")
        if via == "faded-older":
            monkeypatch.setattr(other, "_older_than_store", lambda: 999)
        begin = rt._store._begin_immediate

        def edit_before_lock():
            monkeypatch.setattr(rt._store, "_begin_immediate", begin)
            if faded:
                other.correct("The residency starts in May.", target_id=current)
            else:
                other.correct_memory(current, "The residency starts in May.", person=True)
            begin()

        monkeypatch.setattr(rt._store, "_begin_immediate", edit_before_lock)
        if via == "person":
            with pytest.raises(NothingChanged):
                rt.forget_memory(current, person=True)
        else:
            reply = rt.correct("", query=QUERY, action="forget")
            assert "Nothing was archived" in reply
        assert rt._store.get_engram(lesson).state == "active"
        assert _live(db, "starts in May") == (NEW_MEANING, "agent")
    finally:
        rt.close()
        other.close()


def test_a_natural_fade_still_allows_correction(db):
    rt = _runtime(db)
    try:
        saved = rt.capture(ORIGINAL, impact=MEANING)
        first = saved.split("Memory ID: ")[1].split()[0]
        note = saved.split("Continuity note ID: ")[1].split()[0]
        rt._store.archive_hypomnema_entry(note, reason="expired", **rt._scope_args())
        rt._store.archive_engram(rt._store.get_engram(first), reason="decay_below_threshold")
        rt.correct(CORRECTED, target_id=first)
        assert _live(db, "five weeks") == (MEANING, "agent")
    finally:
        rt.close()


def test_recall_during_a_correction_cannot_leave_two_live_memories(db, monkeypatch):
    rt = _runtime(db)
    other = _runtime(db)
    try:
        saved = rt.capture(ORIGINAL, impact=MEANING)
        first = saved.split("Memory ID: ")[1].split()[0]
        rt._store.archive_engram(rt._store.get_engram(first), reason="decay_below_threshold")
        prepare = rt._encoder.prepare

        def recall_during_edit(**kwargs):
            replacement = prepare(**kwargs)
            assert ORIGINAL in other.recall(first)
            assert other._store.get_engram(first).state == "active"
            return replacement

        monkeypatch.setattr(rt._encoder, "prepare", recall_during_edit)
        reply = rt.correct(CORRECTED, target_id=first)
        assert _live(db, "Lisbon") == (MEANING, "agent")
        assert "changed" in reply
    finally:
        rt.close()
        other.close()


@pytest.mark.parametrize("via", ["id", "query", "person"])
@pytest.mark.parametrize("action", ["forget", "update", "mark_standing"])
def test_a_correction_checks_again_after_preparation(db, monkeypatch, via, action):
    rt = _runtime(db)
    other = _runtime(db)
    try:
        saved = rt.capture(ORIGINAL, impact=MEANING)
        first = saved.split("Memory ID: ")[1].split()[0]
        prepare = rt._encoder.prepare

        def competing_write(**kwargs):
            replacement = prepare(**kwargs)
            other.correct(CORRECTED if action == "update" else "", target_id=first, action=action)
            return replacement

        monkeypatch.setattr(rt._encoder, "prepare", competing_write)
        if via == "person":
            with pytest.raises(NothingChanged, match="changed"):
                rt.correct_memory(first, "Too late.", person=True)
        else:
            target = {"query": QUERY} if via == "query" else {"target_id": first}
            assert "changed" in rt.correct("Too late.", **target)
        if action == "mark_standing":
            assert rt._store.standing_mark(first)
            assert _live(db, ORIGINAL) == (MEANING, "agent")
        else:
            assert rt._store.archive_reason(first) == f"simple_correction_{action}"
            if action == "update":
                assert _live(db, "five weeks") == (MEANING, "agent")
        with sqlite3.connect(db) as conn:
            assert not conn.execute("SELECT 1 FROM engrams WHERE content = 'Too late.'").fetchone()
            assert not conn.execute("SELECT 1 FROM hypomnema_entries WHERE content = 'Too late.'").fetchone()
    finally:
        rt.close()
        other.close()


@pytest.mark.parametrize("change", ["wakes", "goes quiet", "fades"])
def test_a_memory_that_only_wakes_or_fades_meanwhile_is_still_corrected(db, monkeypatch, change):
    """Upkeep or another session's recall can move a memory while a correction
    is prepared. It's the same memory with the same words, so the correction
    is saved, and one version stays in use."""
    rt = _runtime(db)
    other = _runtime(db)
    try:
        first = rt.capture(ORIGINAL, impact=MEANING).split("Memory ID: ")[1].split()[0]
        if change == "wakes":
            memory = rt._store.get_engram(first)
            memory.state = "dormant"
            rt._store.save_engram(memory)
        prepare = rt._encoder.prepare

        def moved_meanwhile(**kwargs):
            replacement = prepare(**kwargs)
            other._ensure_init()
            memory = other._store.get_engram(first)
            if change == "wakes":
                assert ORIGINAL in other.recall(first)
                assert other._store.get_engram(first).state == "active"
            elif change == "goes quiet":
                memory.state = "dormant"
                other._store.save_fading([memory])
                assert other._store.get_engram(first).state == "dormant"
            else:
                other._store.archive_engram(memory, reason="decay_below_threshold")
            return replacement

        monkeypatch.setattr(rt._encoder, "prepare", moved_meanwhile)
        rt.correct(CORRECTED, target_id=first)

        assert _live(db, "Lisbon") == (MEANING, "agent")
        assert _live(db, "five weeks") == (MEANING, "agent")
        assert rt._store.archive_reason(first) == "simple_correction_update"
    finally:
        rt.close()
        other.close()


def test_correcting_a_replaced_memory_that_came_back_replaces_that_one(db):
    """Older code could bring back a memory a correction had replaced. Naming
    it corrects the words that were named, not the newer version's."""
    rt = _runtime(db)
    try:
        old = rt.capture(ORIGINAL).split("Memory ID: ")[1].split()[0]
        rt.correct("The Porto fellowship is for painters.", target_id=old)
        memory = rt._store.get_engram(old)
        newer = memory.lineage.superseded_by
        assert newer
        memory.state = "active"
        rt._store.save_engram(memory)

        rt.correct(CORRECTED, target_id=old)

        assert rt._store.get_engram(old).state == "archived"
        assert rt._store.get_engram(newer).state == "active"
        _live(db, "Lisbon")
        _live(db, "five weeks")
    finally:
        rt.close()


@pytest.mark.parametrize("another", [True, False], ids=["another-note", "no-other-note"])
@pytest.mark.parametrize("reason", ["user_requested", "simple_correction_update"])
def test_words_that_name_a_withdrawn_memory_reach_the_one_still_held(db, reason, another):
    """The advanced forget, and a correction made by 0.3, put a memory away and
    left its note active. A correction by words that name that note first lands
    on the next one they name, or is captured: the agent's words are kept."""
    rt = _runtime(db)
    try:
        gone = rt.capture(ORIGINAL).split("Memory ID: ")[1].split()[0]
        if another:
            held = rt.capture("The Lisbon residency starts in May.").split("Memory ID: ")[1].split()[0]
        rt._store.archive_engram(rt._store.get_engram(gone), reason=reason)

        said = rt.correct(CORRECTED, query="writing residency in Lisbon")

        assert "Nothing was saved" not in said
        _live(db, "five weeks")
        assert rt._store.archive_reason(gone) == reason
        if another:
            assert rt._store.archive_reason(held) == "simple_correction_update"
            _live(db, "Lisbon")
        else:
            assert "captured as new continuity" in said
    finally:
        rt.close()


def test_many_withdrawn_notes_never_hide_the_one_still_held(db):
    """They're left out before the search counts to its limit, not after."""
    query = "writing residency in Lisbon this spring"
    rt = _runtime(db)
    try:
        saved = rt.capture(ORIGINAL)
        held = saved.split("Memory ID: ")[1].split()[0]
        note = saved.split("Continuity note ID: ")[1].split()[0]
        for number in range(12):
            gone = rt.capture(f"The writing residency in Lisbon this spring, {number}.")
            gone = gone.split("Memory ID: ")[1].split()[0]
            rt._store.archive_engram(rt._store.get_engram(gone), reason="user_requested")
        closest = rt._store.search_hypomnema(query, **rt._scope_args(), limit=10, live_only=False)
        assert note not in {found["id"] for found in closest}, "premise: ten withdrawn notes come first"

        rt.correct(CORRECTED, query=query)

        assert rt._store.archive_reason(held) == "simple_correction_update"
        _live(db, "Lisbon")
    finally:
        rt.close()


def test_direct_recall_distinguishes_a_lesson_from_a_persons_correction(db):
    rt = _runtime(db)
    try:
        old = rt.capture("Kit avoids flying.", impact="Exclude flights.", signed_as="Rowan")
        first = old.split("Memory ID: ", 1)[1].split()[0]
        assert "What it changed: Exclude flights." in rt.recall(query=first)
        new = rt.correct_memory(first, "I now prefer the fastest trip, including flights.", person=True)["id"]
    finally:
        rt.close()
    rt = _runtime(db)
    try:
        shown = rt.recall(query=new)
        assert "I now prefer the fastest trip" in shown and "Exclude flights." in shown
        assert "from before this correction (it may no longer hold): Exclude flights." in shown
        assert "Kit avoids flying" not in shown and "What it changed:" not in shown
    finally:
        rt.close()


def test_a_lesson_written_with_the_correction_is_not_called_an_old_one(db):
    """Most corrections say what they changed themselves (102 of 160 on a real
    store). That lesson is the correction's own, and recalled as such."""
    rt = _runtime(db)
    try:
        first = rt.capture("Kit avoids flying.", impact="Exclude flights.", signed_as="Rowan")
        first = first.split("Memory ID: ", 1)[1].split()[0]
        rt.correct("Kit now prefers the fastest trip.", target_id=first, impact="Offer flights first.",
                   signed_as="Rowan")
        new = rt._store._get_conn().execute(
            "SELECT id FROM engrams WHERE state != 'archived' AND content LIKE 'Kit now%'").fetchone()[0]
        assert "What it changed: Offer flights first." in rt.recall(query=new)
        assert "may no longer hold" not in rt.recall(query=new)
    finally:
        rt.close()


@pytest.mark.parametrize("impact, line", [
    (None, "I now prefer the fastest trip, including flights."),
    ("Offer flights first.", "Offer flights first."),
])
def test_a_message_brings_the_correction_not_what_the_old_words_meant(db, impact, line):
    """A cue shows one line of a memory. For one corrected without a new
    impact that line was the old lesson, alone: "Exclude flights.", to
    someone who had just said flights were fine."""
    from mnemos.simple_runtime import cue_memories

    rt = _runtime(db)
    try:
        first = rt.capture("Kit avoids flying on every trip.", impact="Exclude flights.", signed_as="Rowan")
        first = first.split("Memory ID: ", 1)[1].split()[0]
        said = {} if impact is None else {"impact": impact}
        rt.correct("I now prefer the fastest trip, including flights.", target_id=first, signed_as="Rowan", **said)
        found = cue_memories(rt._store, None, "Which flights make the fastest trip to Lisbon?",
                             agent_id="t", person_id="p", project_scope="g")
    finally:
        rt.close()
    assert [item["text"] for item in found if line in item["text"]], found
    assert not any("Exclude flights" in item["text"] for item in found)


def _corrected(db, first, meant, now, **said):
    """A memory captured with what it meant, corrected; then a new session."""
    rt = _runtime(db)
    try:
        made = rt.capture(first, impact=meant, signed_as="Rowan").split("Memory ID: ", 1)[1].split()[0]
        rt.correct(now, target_id=made, signed_as="Rowan", **said)
    finally:
        rt.close()
    return _runtime(db)


FLIGHTS = ("Kit avoids flying on every trip.", "Exclude flights.", "I now prefer the fastest trip, including flights.")


@pytest.mark.parametrize("first, meant, now", [FLIGHTS, (ORIGINAL, MEANING, CORRECTED)])
def test_waking_shows_the_correction_then_what_it_meant_before(db, first, meant, now):
    """"Exclude flights. (just now)" woke every session after the person had
    said flights were fine (#44). The corrected words come first. What it meant
    stays, marked: most corrections fix a detail, and the lesson still holds."""
    rt = _corrected(db, first, meant, now)
    try:
        text = rt.context()
    finally:
        rt.close()
    assert f"- {now} From before this correction (it may no longer hold): {meant} (just now)" in text, text
    assert f"- {meant}" not in text, text


def test_waking_shows_a_lesson_written_with_the_correction_alone(db):
    rt = _corrected(db, *FLIGHTS, impact="Offer flights first.")
    try:
        text = rt.context()
    finally:
        rt.close()
    assert "- Offer flights first. (just now)" in text, text
    assert "Exclude flights" not in text and "From before this correction" not in text, text


@pytest.mark.parametrize("said, line", [({}, FLIGHTS[2]), ({"impact": "Offer flights first."}, "Offer flights first.")])
def test_one_line_for_a_memory_is_never_the_old_lesson(db, said, line):
    """The graph section of a briefing has one line for each memory (#44)."""
    from mnemos.interface.context_packet import _append_graph, _serialize_retrieval_result
    from mnemos.retrieval.reactive import RetrievalResult

    rt = _corrected(db, *FLIGHTS, **said)
    try:
        rt.context()
        entries = [_serialize_retrieval_result(RetrievalResult(engram=engram, score=0.8), rt._store)
                   for engram in rt._store.get_active_engrams(agent_id="t", limit=5)]
    finally:
        rt.close()
    text, _ = _append_graph({"include_engrams": True, "shown": {}, "mnemos_engrams": entries}, "Intro", 2000)
    assert f"- {line} [" in text, text
    assert "Exclude flights" not in text, text


def _live(db, words):
    """(impact, impact_source) of the one live memory containing ``words``.

    Read on a fresh connection, not through the runtime that wrote it.
    """
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute(
            "SELECT impact, impact_source FROM engrams "
            "WHERE state != 'archived' AND content LIKE ?",
            (f"%{words}%",),
        ).fetchall()
    finally:
        conn.close()
    assert len(rows) == 1, rows
    return rows[0]


def _correct(rt, path, captured, correction, **impact):
    """Correct the captured memory the way an agent would, by id or by query.

    ``impact`` is passed only when a test gives one, so the default is what
    gets exercised: an agent correcting a detail passes no impact at all.
    """
    if path == "by-memory-id":
        memory_id = re.search(r"Memory ID: (\S+)", captured).group(1)
        return rt.correct(correction=correction, target_id=memory_id, **impact)
    return rt.correct(correction=correction, query=QUERY, **impact)


@pytest.mark.parametrize("path", ["by-memory-id", "by-query"])
def test_a_correction_keeps_what_the_memory_meant(db, path):
    rt = _runtime(db)
    try:
        captured = rt.capture(content=ORIGINAL, impact=MEANING)
        result = _correct(rt, path, captured, CORRECTED)
    finally:
        rt.close()

    impact, source = _live(db, "five weeks")
    assert impact == MEANING, (
        "the replacement lost what the memory meant; it carries a "
        f"placeholder instead: {impact!r}"
    )
    assert source == "agent", source
    # The agent is told what was kept, so it can see a meaning that no
    # longer holds.
    assert f'Kept what it meant: "{MEANING}"' in result, result


@pytest.mark.parametrize("path", ["by-memory-id", "by-query", "fresh"])
def test_a_new_impact_is_what_the_correction_means(db, path):
    rt = _runtime(db)
    try:
        captured = rt.capture(content=ORIGINAL, impact=MEANING)
        if path == "fresh":
            # No target and no query: the correction is captured as new.
            result = rt.correct(correction=CORRECTED, impact=NEW_MEANING)
        else:
            result = _correct(rt, path, captured, CORRECTED, impact=NEW_MEANING)
    finally:
        rt.close()

    impact, source = _live(db, "five weeks")
    assert impact == NEW_MEANING, impact
    # Labelled exactly as capture labels an impact the agent wrote.
    assert source == "agent", source
    assert "Kept what it meant" not in result, result


def test_the_newest_meaning_is_the_one_kept(db):
    """A note corrected twice keeps what its latest memory meant.

    The note still points at the memory first captured, as well as at the
    latest replacement. Carrying from the first would quietly undo a meaning
    the agent gave in between.
    """
    rt = _runtime(db)
    try:
        rt.capture(content=ORIGINAL, impact=MEANING)
        rt.correct(correction=CORRECTED, query=QUERY, impact=NEW_MEANING)
        result = rt.correct(
            correction="She got a writing residency in Lisbon: four weeks, starting in March.",
            query=QUERY,
        )
    finally:
        rt.close()

    impact, source = _live(db, "four weeks")
    assert impact == NEW_MEANING, impact
    assert source == "agent", source
    assert f'Kept what it meant: "{NEW_MEANING}"' in result, result


@pytest.mark.parametrize(
    ("impact", "impact_source"),
    [
        ("Durable continuity captured from the session.", "template"),
        # A row from before provenance was recorded: the phrase is the test.
        ("Durable continuity captured from the session.", ""),
        ("", ""),
    ],
    ids=["template", "legacy-phrase", "none"],
)
@pytest.mark.parametrize("path", ["by-memory-id", "by-query"])
def test_a_placeholder_is_never_carried_as_meaning(db, path, impact, impact_source):
    rt = _runtime(db)
    try:
        captured = rt.capture(content=ORIGINAL, impact=impact, impact_source=impact_source)
        result = _correct(rt, path, captured, CORRECTED)
    finally:
        rt.close()

    kept, source = _live(db, "five weeks")
    # Nothing true to carry, so the replacement means nothing yet: its impact
    # stays empty, as a capture's does without one. The server's own words
    # ("Correction to earlier continuity.") are no one's meaning.
    assert (kept, source) == ("", ""), (kept, source)
    assert PLACEHOLDER[path] not in result, result
    assert "Kept what it meant" not in result, result


def test_an_impact_given_by_note_id_is_what_the_correction_means(db):
    """A note and its memory are one capture, so correcting by the note's id
    replaces its memory too, and the impact has a memory to hold it. The same
    id given again reaches the version now in use, and keeps its meaning."""
    rt = _runtime(db)
    try:
        captured = rt.capture(content=ORIGINAL, impact=MEANING)
        note_id = re.search(r"Continuity note ID: (\S+)", captured).group(1)
        result = rt.correct(correction=CORRECTED, target_id=note_id, impact=NEW_MEANING)
        given = _live(db, "five weeks")
        again = rt.correct(
            correction="She got a writing residency in Lisbon: four weeks, starting in March.",
            target_id=note_id,
        )
    finally:
        rt.close()

    assert result.startswith(f"Updated continuity note {note_id}."), result
    assert "The impact was not saved" not in result, result
    assert given == (NEW_MEANING, "agent")
    assert "had already been replaced by a correction" in again, again
    assert f'Kept what it meant: "{NEW_MEANING}"' in again, again
    assert _live(db, "four weeks") == (NEW_MEANING, "agent")


@pytest.mark.parametrize("module", ["mnemos.simple_mcp:simple_mcp", "mnemos.mcp_server:mcp"])
def test_both_tool_surfaces_take_an_impact(module):
    import asyncio
    import importlib

    pytest.importorskip("mcp")
    name, attr = module.split(":")
    server = getattr(importlib.import_module(name), attr)
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    assert "impact" in wire(tools["mnemos_correct"])["inputSchema"]["properties"]


def test_the_correct_tool_passes_impact_through(tmp_path):
    """Over the real protocol: the server writes, this process reads back."""
    pytest.importorskip("mcp")
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    db = str(tmp_path / "stdio.db")

    def _text(result):
        return "\n".join(
            block.text for block in result.content
            if getattr(block, "type", None) == "text"
        )

    async def run():
        params = StdioServerParameters(
            command=sys.executable,
            args=[
                "-m", "mnemos.cli", "serve", "--mode", "simple",
                "--db-path", db,
                "--agent-id", "meaning", "--person-id", "tester",
                "--project-scope", "stdio",
            ],
        )
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()

                captured = await session.call_tool(
                    "mnemos_capture", {"content": ORIGINAL, "impact": MEANING}
                )
                assert not wire(captured)["isError"], _text(captured)

                kept = await session.call_tool(
                    "mnemos_correct", {"correction": CORRECTED, "query": QUERY}
                )
                assert not wire(kept)["isError"], _text(kept)
                assert f'Kept what it meant: "{MEANING}"' in _text(kept), _text(kept)

                given = await session.call_tool(
                    "mnemos_correct",
                    {
                        "correction": "She got a writing residency in Lisbon: four weeks, starting in March.",
                        "query": QUERY,
                        "impact": NEW_MEANING,
                    },
                )
                assert not wire(given)["isError"], _text(given)

    anyio.run(run)

    assert _live(db, "four weeks") == (NEW_MEANING, "agent")
