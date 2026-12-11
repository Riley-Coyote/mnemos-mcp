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

from mnemos.authorship import (
    declared_names,
    introduced_as,
    same_mind,
    session_introduction_key,
    session_introduction_record,
)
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


# ── Name and model, both kept ──


def test_a_named_mind_keeps_its_model_and_signs_with_its_name(runtime, monkeypatch):
    """Introduced with its model id and its name, the session signs a write
    that forgets signed_as with the name, and keeps the model: in the store's
    agent_model, the line that gave the name, and the session's own record
    (which the quiet hours read for the engine)."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SESSION)
    answer = runtime.introduce(OPUS, agent_name="Rowan")
    assert "Notes you write in this session are signed Rowan." in answer
    assert runtime.author_model() == "Rowan"
    assert runtime.author_model("claude-opus-6") == "claude-opus-6"     # signed_as first
    runtime.capture("The beans need netting.")
    [note] = [n for n in runtime._store.search_hypomnema("beans", **SCOPE)]
    assert note["author_model"] == "Rowan"
    assert runtime._get_meta("agent_model") == OPUS
    assert runtime._get_meta("agent_name_model") == "opus"
    assert introduced_as(runtime._store.get_meta(session_introduction_key(SESSION))) == (OPUS, "Rowan")


def test_the_operators_model_still_signs_first(runtime, monkeypatch):
    monkeypatch.setenv("MNEMOS_AGENT_MODEL", "gpt-5.1")
    runtime.introduce(OPUS, agent_name="Rowan")
    assert runtime.author_model() == "gpt-5.1"
    assert runtime._get_meta("agent_model") == "gpt-5.1"


def test_an_introduction_without_a_name_signs_with_the_model(runtime):
    runtime.introduce(OPUS, agent_name="Rowan")
    runtime.introduce(OPUS)
    assert runtime.author_model() == OPUS
    assert runtime._get_meta("agent_name") == "Rowan"   # the line keeps its name


def test_the_next_session_of_a_named_mind_wakes_as_itself_and_its_page_agrees(runtime, tmp_path):
    """One session introduces itself as the instructions say and writes
    without signed_as; the next is read by the hook as the model id. It wakes
    as Rowan, and its page calls it Rowan and counts both the name's and the
    model's memories as its own."""
    runtime.introduce(OPUS, agent_name="Rowan")
    runtime.capture("Sam waters at dawn.", signed_as=OPUS)       # before it signed with its name
    runtime.capture("The beans need netting.")
    runtime.handoff("Where I stopped: the bean netting. Next: the tomatoes.")
    packet = _packet(runtime, reader_model=OPUS_6)
    assert packet["voice"] == "self" and "### where i was" in packet["prompt"]

    from mnemos.companion.export import Exporter

    life, memories = Exporter.for_scope(db_path=str(runtime.db_path), **SCOPE).export()
    who = life["identity"]
    assert (who["name"], who["agentName"], who["model"]) == ("Rowan", "Rowan", OPUS)
    signed = {m["model"] for m in memories["memories"]}
    assert signed == {OPUS, "Rowan"}
    page = _page_signatures(who, sorted(signed))
    assert page == ["signed Rowan", "signed Rowan"]


def _page_signatures(who, models):
    import base64
    import json
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    words = Path(__file__).resolve().parents[1] / "mnemos/companion/page/shared/words.js"
    program = (
        "globalThis.location = { search: '' };\n"
        "const w = await import('data:text/javascript;base64,"
        + base64.b64encode(words.read_bytes()).decode() + "');\n"
        f"const who = {json.dumps(who)};\n"
        f"console.log(JSON.stringify({json.dumps(models)}.map((m) => w.signedBy({{model: m}}, who))));"
    )
    done = subprocess.run([node, "--input-type=module", "-e", program], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr[-1000:]
    return json.loads(done.stdout)


def test_the_instructions_keep_the_model_and_sign_with_the_name():
    from mnemos.integrations.hermes.tools import TOOL_SCHEMAS
    from mnemos.mcp_server import ADVANCED_INSTRUCTIONS
    from mnemos.simple_tools import SERVER_INSTRUCTIONS

    assert "signed_as: a name the human gave you, else your exact model id" in SERVER_INSTRUCTIONS
    assert len(ADVANCED_INSTRUCTIONS) <= 2048
    [introduce] = [tool for tool in TOOL_SCHEMAS if tool["name"] == "mnemos_introduce"]
    words = " ".join(introduce["description"].split())
    assert "also pass it as agent_name, and sign your writes with it (signed_as)" in words
    assert "agent_model stays your model id either way" in words
    assert "as agent_model and signed_as too" not in words


def test_a_name_that_cant_sign_is_said(runtime):
    """A name with a space ("Ash Wood") is kept as the mind's name, but a
    signature is one word, so the session's writes are signed with the model
    id; introduce says so instead of promising the name signs."""
    said = runtime.introduce(OPUS, agent_name="Ash Wood")
    assert "Notes you write in this session are signed Opus 5.5 (claude-opus-5-5)." in said, said
    assert "Ash Wood" in said and "one word" in said, said
    assert runtime.author_model() == OPUS
