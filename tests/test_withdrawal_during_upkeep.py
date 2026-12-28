"""A pass that already read a memory must respect a later withdrawal."""

import pytest

from mnemos.consolidation.connection_discovery import run_connection_discovery
from mnemos.consolidation.decay import run_decay_pass
from mnemos.consolidation.softening import run_softening_pass
from mnemos.simple_runtime import MnemosRuntime


@pytest.mark.parametrize("step", ["links", "fading", "threshold", "natural"])
def test_withdrawal_during_upkeep(tmp_path, monkeypatch, step):
    monkeypatch.setenv("MNEMOS_MAINTENANCE", "inline")
    scope = dict(agent_id="demo", person_id="kit", project_scope="trial")
    db = tmp_path / "trial.db"
    reader = MnemosRuntime(db_path=db, **scope)
    person = MnemosRuntime(db_path=db, **scope)
    withdrawn = []

    def pause(memory):
        if not withdrawn:
            person.forget_memory(memory.id, person=True)
            withdrawn.append(memory)

    try:
        for n in range(4):
            reader.capture(f"Teal lantern {n} opens at four.")
        store = reader._store
        if step == "links":
            search = store.search_fts

            def after_search(*args, **kwargs):
                hits = search(*args, **kwargs)
                pause(hits[0])
                return hits

            monkeypatch.setattr(store, "search_fts", after_search)
            run_connection_discovery(store, **scope)
        else:
            with store.transaction() as conn:
                conn.execute("UPDATE engrams SET accessibility = ? WHERE state = 'active'",
                             (0.04 if step == "fading" else 0.001,))
            if step == "fading":
                save = store.save_fading

                def before_save(rows, **kwargs):
                    pause(rows[0])
                    count = save(rows, **kwargs)
                    assert count == len(rows) - 1
                    return count

                monkeypatch.setattr(store, "save_fading", before_save)
            else:
                archive = store.archive_engram

                def before_archive(memory, **kwargs):
                    if step == "threshold":
                        pause(memory)
                    return archive(memory, **kwargs)

                monkeypatch.setattr(store, "archive_engram", before_archive)
            monkeypatch.setattr("mnemos.consolidation.decay.LivedClock.hours_between", lambda *a, **kw: 100)
            stats = run_decay_pass(store, {"stability_decay_factor": 0}, **scope)
            if step == "fading":
                assert stats["engrams_dormant"] == stats["engrams_decayed"] == 3
            elif step == "threshold":
                assert stats["engrams_archived"] == 3

        if step == "natural":
            key = conn.execute("SELECT id FROM archive WHERE archive_reason='decay_below_threshold'").fetchone()[0]
            assert "Teal lantern" in person.recall(key)
            assert store.get_engram(key).state == "active"
        else:
            memory, = withdrawn
            assert store.get_engram(memory.id).state == "archived"
            assert store.archive_reason(memory.id) == "forgotten_by_person"
            assert memory.content not in person.recall(memory.id)
    finally:
        person.close()
        reader.close()


LESSON = "Ask about the lantern hours before promising a visit."
WORDS = "Teal lantern keeper opens the north gallery at four, and closes it when the fog comes in."


def _faded(runtime, *, impact=None):
    """A memory old and faint enough for a softening pass to settle."""
    said = runtime.capture(WORDS, impact=impact, signed_as="Rowan")
    memory_id = said.split("Memory ID: ", 1)[1].split()[0]
    with runtime._store.transaction() as conn:
        conn.execute("UPDATE engrams SET created_at = '2020-01-01T00:00:00+00:00', "
                     "last_accessed = '2020-01-01T00:00:00+00:00', accessibility = 0.1 WHERE id = ?", (memory_id,))
    return memory_id


@pytest.fixture
def two(tmp_path, monkeypatch):
    """The pass's own connection to a store, and the person's."""
    monkeypatch.setenv("MNEMOS_MAINTENANCE", "inline")
    scope = dict(agent_id="demo", person_id="kit", project_scope="trial")
    reader = MnemosRuntime(db_path=tmp_path / "trial.db", **scope)
    person = MnemosRuntime(db_path=tmp_path / "trial.db", **scope)
    reader._ensure_init()
    yield reader, person
    person.close()
    reader.close()


def _withdraw_when(monkeypatch, owner, name, withdraw):
    """Have ``withdraw`` run once, as the pass reaches ``owner.name``: after it
    read the memory, before it writes."""
    call, done = getattr(owner, name), []

    def first(*args, **kwargs):
        result = call(*args, **kwargs)
        if not done:
            done.append(True)
            withdraw()
        return result

    monkeypatch.setattr(owner, name, first)
    return done


def _lessons(store):
    return [row[0] for row in store._get_conn().execute(
        "SELECT id FROM engrams WHERE tags LIKE '%lesson%' AND state != 'archived'")]


@pytest.mark.parametrize("how", ["forgotten", "corrected"])
def test_a_memory_withdrawn_as_it_fades_teaches_nothing(two, monkeypatch, how):
    reader, person = two
    memory_id = _faded(reader, impact=LESSON)

    def withdraw():
        if how == "forgotten":
            person.forget_memory(memory_id, person=True)
        else:
            person.correct_memory(memory_id, "The lantern keeper opens at six.", person=True)

    store = reader._store
    done = _withdraw_when(monkeypatch, store, "search_fts", withdraw)
    stats = run_softening_pass(store, {}, None, agent_id="demo")

    assert done
    assert store.get_engram(memory_id).state == "archived"
    assert _lessons(store) == []
    assert not stats.get("lessons_created") and not stats.get("lessons_reinforced")


def test_a_memory_forgotten_while_its_words_soften_stays_forgotten(two, monkeypatch):
    from mnemos.consolidation import softening

    reader, person = two
    memory_id = _faded(reader)
    done = _withdraw_when(monkeypatch, softening, "_conserve",
                          lambda: person.forget_memory(memory_id, person=True))
    stats = run_softening_pass(reader._store, {"soften_without_model": True}, None, agent_id="demo")

    kept = reader._store.get_engram(memory_id)
    assert done and stats["engrams_softened"] == 0
    assert kept.state == "archived" and kept.content == WORDS
    assert reader._store.archive_reason(memory_id) == "forgotten_by_person"


def test_a_lesson_forgotten_as_another_memory_strengthens_it_stays_forgotten(two, monkeypatch):
    reader, person = two
    store = reader._store
    _faded(reader, impact=LESSON)
    run_softening_pass(store, {}, None, agent_id="demo")
    first, = _lessons(store)
    reader.capture("The south stair is locked on Sundays.", impact=LESSON, signed_as="Rowan")
    with store.transaction() as conn:
        conn.execute("UPDATE engrams SET created_at = '2020-01-01T00:00:00+00:00', accessibility = 0.1 "
                     "WHERE content LIKE 'The south stair%'")

    done = _withdraw_when(monkeypatch, store, "search_fts", lambda: person.forget_memory(first, person=True))
    run_softening_pass(store, {}, None, agent_id="demo")

    assert done
    assert store.get_engram(first).state == "archived"
    assert store.archive_reason(first) == "forgotten_by_person"


def test_a_memory_forgotten_during_the_repair_of_softened_words_stays_forgotten(two, monkeypatch):
    from mnemos.consolidation.softening import repair_rule_based_softening

    reader, person = two
    store = reader._store
    memory_id = _faded(reader)
    memory = store.get_engram(memory_id)
    memory.add_version(reason="softening")
    memory.content, memory.resolution = "An impression related to Teal... [faded]", 0.2
    store.save_engram(memory)

    done = _withdraw_when(monkeypatch, store, "get_active_engrams",
                          lambda: person.forget_memory(memory_id, person=True))
    repair_rule_based_softening(store, agent_id="demo")

    assert done
    assert store.get_engram(memory_id).state == "archived"


def test_a_forgotten_memory_is_not_asked_what_it_taught(two):
    """The pass lists what to ask about; the asking comes after it."""
    reader, person = two
    memory_id = _faded(reader)
    stats = run_softening_pass(reader._store, {}, None, agent_id="demo")
    assert stats["awaiting_impact"] == [memory_id]
    person.forget_memory(memory_id, person=True)

    reader._enqueue_lesson_reflections(stats)

    asked = reader._store._get_conn().execute(
        "SELECT COUNT(*) FROM reflection_queue WHERE target_id = ? AND kind IN ('lesson', 'fact')",
        (memory_id,)).fetchone()[0]
    assert asked == 0
