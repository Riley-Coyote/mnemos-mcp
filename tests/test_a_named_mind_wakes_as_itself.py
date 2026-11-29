"""A mind its person named wakes as itself.

Rowan is an Opus its person named. It signs with its name, so the store's
resident is "Rowan", while the reader the SessionStart hook names is the
harness's model id. Every session woke as a guest in its own memory: "This
memory is mostly Rowan's; if I'm not Rowan, I'm visiting." The name is the
line that gave it (meta ``agent_name_model``), so a reader of that line, or a
reader whose session introduced itself with the name, is the mind. Another
line's reader is still a guest.
"""

from __future__ import annotations

import re

import pytest

from mnemos.authorship import declared_names, same_mind, session_introduction_key, session_introduction_record
from mnemos.core.belief import Belief
from mnemos.interface.context_packet import build_context_packet, reader_voice, resident_model
from mnemos.simple_runtime import MnemosRuntime

OPUS = "claude-opus-5-5"
OPUS_6 = "claude-opus-6"
SCOPE = {"agent_id": "rowan", "person_id": "sam", "project_scope": "garden"}
SESSION = "5e55a0b1-aaaa-4aaa-8aaa-111111111111"


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.delenv("MNEMOS_AGENT_MODEL", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    rt = MnemosRuntime(db_path=str(tmp_path / "memory.db"), use_dedicated_model=False, **SCOPE)
    rt._ensure_init()
    yield rt
    rt.close()


def _rowans(rt, giver=OPUS):
    """Rowan's memory: introduced as ``giver`` with its name, two notes
    signed with the name, one from before it was named, a handoff and a belief
    signed with the name."""
    rt.introduce(giver, agent_name="Rowan")
    for text, model in (("The beans need netting.", "Rowan"), ("The shed key is under the pot.", "Rowan"),
                        ("Sam waters at dawn.", OPUS)):
        rt._store.write_hypomnema_entry(text, **SCOPE, source="observed", entry_kind="continuity",
                                        authored_by="agent", author_id="rowan", author_model=model)
    rt._store.write_handoff("Where I stopped: the bean netting. Next: the tomatoes.", **SCOPE,
                            author_model="Rowan", author_session="0ld5e55-aaaa-4aaa-8aaa-111111111111")
    rt._store.save_belief(Belief(agent_id=SCOPE["agent_id"], content="Sam would rather be asked than guessed for.",
                                 confidence=0.8, author_model="Rowan", source="agent"))


def _packet(rt, **kwargs):
    return build_context_packet(rt._store, **SCOPE, mark_surfaced=False, **kwargs)


def test_the_hooks_reader_wakes_as_rowan(runtime):
    _rowans(runtime)
    packet = _packet(runtime, reader_model=OPUS)
    assert packet["voice"] == "self"
    prompt = packet["prompt"]
    assert "visiting" not in prompt
    assert "Sam would rather be asked than guessed for." in prompt
    assert "### where i was" in prompt           # the handoff signed Rowan is its own
    assert "a colleague" not in prompt


def test_a_later_version_of_the_line_wakes_as_rowan_too(runtime):
    _rowans(runtime)
    assert _packet(runtime, reader_model=OPUS_6)["voice"] == "self"


def test_another_line_is_a_guest_in_rowans_memory(runtime):
    _rowans(runtime)
    packet = _packet(runtime, reader_model="claude-sonnet-5-5")
    assert packet["voice"] == "guest"
    assert "This memory is mostly Rowan's; I'm Sonnet 5.5, visiting." in packet["prompt"]
    assert "Sam would rather be asked than guessed for." not in packet["prompt"]
    assert "a colleague" in packet["prompt"]


def test_a_reader_no_one_named_is_told_whose_memory_it_is_by_name(runtime):
    _rowans(runtime)
    assert "This memory is mostly Rowan's; if I'm not Rowan, I'm visiting." in _packet(runtime)["prompt"]


def test_a_session_that_introduced_itself_as_rowan_is_rowan(runtime):
    """A store the older instructions made (the name passed as the model too,
    so the name is its own line): a session that introduced itself as Rowan
    is Rowan, whatever the harness says; another session isn't."""
    _rowans(runtime, giver="Rowan")
    runtime._store.set_meta(session_introduction_key(SESSION), session_introduction_record("Rowan", "Rowan"))
    assert _packet(runtime, reader_model=OPUS, reader_session=SESSION)["voice"] == "self"
    other = "07e55a0b-aaaa-4aaa-8aaa-222222222222"
    assert _packet(runtime, reader_model=OPUS, reader_session=other)["voice"] == "guest"


def test_the_resident_is_rowans_model_so_the_hours_can_run_it(runtime):
    """The name counts with its line; the resident is named by the line's
    newest model id, the model the quiet hours would run."""
    _rowans(runtime)
    assert resident_model(runtime._store, SCOPE) == OPUS


def test_reader_voice_and_same_mind_with_the_name():
    names = declared_names("Rowan", "opus")
    assert names == {"rowan": "opus"}
    assert reader_voice(OPUS, "Rowan", names) == "self"
    assert reader_voice("gpt-5", "Rowan", names) == "guest"
    assert reader_voice(OPUS, "Rowan") == "guest"           # without the name, as before
    assert same_mind("ROWAN", OPUS_6, names)
    assert declared_names("", "opus") == {} and declared_names("Rowan", "") == {}
    assert declared_names("Rowan", "gpt-5") == {"rowan": "gpt"}


def test_rowan_recalls_its_own_handoff_as_its_own(runtime):
    """Introduced as its model with its name, the session reads the handoff
    it signed with the name as its own."""
    _rowans(runtime)
    [note] = runtime._store.live_handoffs(**SCOPE)
    answer = runtime.recall(note["id"])
    assert answer.startswith("Yours"), answer


def test_rowans_belief_is_its_own_to_correct(runtime):
    _rowans(runtime)
    [belief] = runtime._store.get_beliefs(SCOPE["agent_id"], active_only=True)
    answer = runtime.correct("Sam would rather be guessed for.", target_id=belief.id,
                             signed_as="claude-sonnet-5-5")
    assert answer.startswith("This belief is Rowan's to keep, retire or rewrite, not yours."), answer
    answer = runtime.correct("Sam would rather be asked, always.", target_id=belief.id, signed_as=OPUS)
    assert "not yours" not in answer and "Nothing was changed" not in answer, answer


def test_a_question_kept_for_rowan_is_rowans_line_to_answer(runtime):
    """A question an older Mnemos kept for "rowan" (the name, then its own
    line) reaches the Opus session, which can answer it; Sonnet can't."""
    _rowans(runtime)
    result = runtime.capture("The frost came early.", impact="Cover the beds by October.", signed_as=OPUS)
    target = re.search(r"Memory ID: (engram_\w+)", result).group(1)
    runtime._store.enqueue_reflection("belief", target, f"Is there a belief here? [evidence:{target}]",
                                      **SCOPE, for_model="rowan")
    assert [q["for_model"] for q in runtime.pending_reflections(limit=5) if q["kind"] == "belief"] == ["rowan"]
    assert runtime.reflect(target, "x", verdict="hold", signed_as="claude-sonnet-5-5") == (
        "This question is for Rowan, not you. Nothing was changed.")
    assert runtime.reflect(target, "Frost comes early here.", verdict="hold", signed_as=OPUS).startswith(
        "Belief recorded")
