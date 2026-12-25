"""A pass that already read a memory must respect a later withdrawal."""

import pytest

from mnemos.consolidation.connection_discovery import run_connection_discovery
from mnemos.consolidation.decay import run_decay_pass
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
