"""One line, and each version its own beliefs.

A new version of a model wakes in the memory the last one kept, and reads the
other's beliefs as "what i've come to see". A memory of its own would have cost
it everything the two have in common: the work, the person, how they do things.
So a memory can choose a third way (``mnemos identity versions own-beliefs``),
and these tests hold what that means:

- The record is every version's: memories, handoffs and corrections, each line
  signed by whoever wrote it, and named when that wasn't the reader.
- What the person asked for binds every version alike, in the same words, with
  no version's name on it.
- A belief is the version's that formed it. Another takes it up by saying it in
  its own words, which makes a new one and leaves the first exactly as it was.
  Neither can change or retire the other's.

Every other memory stays one mind across versions
(``test_one_mind_across_versions.py``, which this change left as it was).
"""

import json
import os
import re
import shlex
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mnemos.authorship import (
    VERSIONS_OWN, Names, declared_names, each_version, memory_names, model_version, same_mind, same_self,
    versions_key,
)
from mnemos.core.belief import Belief
from mnemos.interface.context_packet import build_context_packet, resident_model
from mnemos.simple_runtime import MnemosRuntime
from mnemos.store.sqlite_store import EngramStore

FIVE = "claude-opus-5-5"
FIVE_1M = "claude-opus-5-5[1m]"
SIX = "claude-opus-5-6"
FABLE = "claude-fable-5-2"
SCOPE = {"agent_id": "nova", "person_id": "riley", "project_scope": "demo"}
SCOPE_ARGS = ["--agent-id", "nova", "--person-id", "riley", "--project-scope", "demo"]

RENDER = "The render is the honest judge."
MINE = "I look at the page itself before I say it's right."
ASKED = "Riley, Nov 3: \"leave the harbour lamps on. every night.\""


def _runtime(db, **scope):
    rt = MnemosRuntime(db_path=str(db), use_dedicated_model=False, **{**SCOPE, **scope})
    rt._ensure_init()
    return rt


@pytest.fixture
def one_mind(tmp_path):
    """A memory that never chose."""
    rt = _runtime(tmp_path / "one-mind.db")
    yield rt
    rt.close()


@pytest.fixture
def runtime(tmp_path):
    """A memory where each version holds its own beliefs."""
    rt = _runtime(tmp_path / "memory.db")
    _choose(rt._store)
    yield rt
    rt.close()


def _choose(store):
    store.set_meta(versions_key(SCOPE["agent_id"]), VERSIONS_OWN)


def _packet(rt, reader="", **kwargs):
    kwargs.setdefault("mark_surfaced", False)
    return build_context_packet(rt._store, **SCOPE, reader_model=reader, person_name="Riley", **kwargs)


def _wake(rt, reader="", **kwargs):
    return _packet(rt, reader, **kwargs)["prompt"]


def _wake_in(rt, reader=""):
    """The wake in ``rt``'s own project."""
    return build_context_packet(rt._store, **rt._scope_args(), reader_model=reader, person_name="Riley",
                                mark_surfaced=False)["prompt"]


def _section(prompt, heading):
    """The words under a heading, up to the next one."""
    assert f"### {heading}\n" in prompt, prompt
    return prompt.split(f"### {heading}\n", 1)[1].split("\n### ", 1)[0]


def _remember(rt, content, model, **kwargs):
    said = rt.capture(content, signed_as=model, **kwargs)
    return re.search(r"Memory ID: (engram_\w+)", said).group(1)


def _believe(rt, content, model, *, on=(), confidence=0.6, days_old=0, session=""):
    belief = Belief(agent_id=SCOPE["agent_id"], content=content, confidence=confidence, source="agent",
                    supporting_engram_ids=list(on), author_model=model, author_session=session)
    if days_old:
        belief.created_at = belief.last_challenged = (
            datetime.now(timezone.utc) - timedelta(days=days_old)).isoformat()
    rt._store.save_belief(belief)
    return belief


def _row(rt, belief_id):
    return dict(rt._store._get_conn().execute("SELECT * FROM beliefs WHERE id = ?", (belief_id,)).fetchone())


def _note(rt, text, model, n):
    rt._store.write_handoff(text, **SCOPE, author_model=model,
                            author_session=f"{n:08d}-aaaa-4aaa-8aaa-111111111111")


# ── Who is who ──


@pytest.mark.parametrize("a, b, mind, itself", [
    (FIVE, FIVE_1M, True, True),
    (FIVE, "us.anthropic.claude-opus-5-5-20261001-v1:0", True, True),
    (FIVE, SIX, True, False),
    (SIX, FABLE, False, False),
    (FIVE, "opus-5.5", True, True),
    (FIVE, "Opus", True, False),
    ("gpt-5", "gpt-5.1", True, False),
    ("gpt-5", "gpt-5-2025-08-07", True, True),
    ("qwen3:30b", "qwen3:latest", True, True),
    ("", SIX, False, False),
])
def test_a_version_is_one_self_however_its_id_is_written(a, b, mind, itself):
    own = Names(each_version=True)
    assert same_mind(a, b, own) is mind
    assert same_self(a, b, own) is itself
    # Until a memory chooses, the two questions are one question.
    assert same_self(a, b) is mind
    assert same_self(a, b, declared_names("Juno", FIVE)) is mind


def test_a_given_name_is_the_version_that_gave_it():
    own = declared_names("Juno", SIX, each_version=True)
    assert model_version("juno", own) == model_version(SIX)
    assert same_self("Juno", SIX, own) and not same_self("Juno", FIVE, own)
    assert same_mind("Juno", FIVE, own), "it stopped being of the line"


def test_a_memory_is_one_mind_until_it_chooses(one_mind, runtime):
    assert not each_version(memory_names(one_mind._store.get_meta, SCOPE))
    assert not memory_names(one_mind._store.get_meta, SCOPE), "nothing said reads as something said"
    names = memory_names(runtime._store.get_meta, SCOPE)
    assert each_version(names)
    assert each_version(names or {}), "`names or {}` lost the choice"


# ── A name of one's own ──


def _in_session(monkeypatch, n, running=""):
    """Speak from harness session ``n``, whose transcript says it runs ``running``."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", f"{n:08d}-bbbb-4bbb-8bbb-222222222222")
    for module in ("authorship", "simple_runtime"):
        monkeypatch.setattr(f"mnemos.{module}.detect_harness_model", lambda environ=None: running)


def _here():
    return os.environ["CLAUDE_CODE_SESSION_ID"]


def test_a_name_belongs_to_the_version_that_first_went_by_it(runtime, monkeypatch):
    """The name used to go to whichever version introduced itself last, and
    everything signed with it went along."""
    _in_session(monkeypatch, 1)
    assert "signed Orla." in runtime.introduce(FIVE, "Orla")
    theirs = _believe(runtime, RENDER, runtime.author_model(), confidence=0.9)
    assert theirs.author_model == "Orla"

    _in_session(monkeypatch, 2)
    said = runtime.introduce(SIX, "orla")
    assert "orla is Opus 5.5's name here, and each has its own" in said
    assert "are signed Opus 5.6 (claude-opus-5-6)." in said
    assert "Nothing was changed" in runtime.reflect(theirs.id, "I don't hold this.", verdict="retire")
    assert RENDER in _section(_wake(runtime, SIX), "what Orla (Opus 5.5) has come to see")

    assert "signed Wren." in runtime.introduce(SIX, "Wren")
    runtime.reflect(theirs.id, MINE, verdict="hold")
    # 5.5 is Orla whichever way it's named, and each reads as itself.
    for reader in (FIVE, FIVE_1M, "Orla"):
        assert f"- {RENDER}\n  Wren (Opus 5.6) holds this too, in their words: {MINE}" in _section(
            _wake(runtime, reader), "what i've come to see")
    assert f"- {MINE}\n" in _section(_wake(runtime, SIX), "what i'm starting to see")


def test_no_version_signs_with_anothers_name(runtime, monkeypatch):
    _in_session(monkeypatch, 1)
    runtime.introduce(FIVE, "Orla")
    assert runtime.author_model("Orla") == "Orla"
    # Told the name by a note, or by the person, a 5.6 still signs as itself.
    _in_session(monkeypatch, 2, running=SIX)
    assert runtime.author_model("Orla") == SIX
    _in_session(monkeypatch, 3)
    runtime.introduce(SIX)
    assert runtime.author_model("Orla") == SIX
    # No one can say what this one runs, so its own word stands.
    _in_session(monkeypatch, 4)
    runtime._session_author = runtime._session_name = ""
    assert runtime.author_model("Orla") == "Orla"


def test_another_kind_of_model_cant_take_the_lines_name(runtime, monkeypatch):
    runtime._set_meta("agent_name", "Orla")
    runtime._set_meta("agent_name_model", "opus")
    _in_session(monkeypatch, 1)
    assert "Orla is Opus's name here" in runtime.introduce("gpt-5", "Orla")
    assert "signed Orla." in runtime.introduce(SIX, "Orla")


def _choose_from_the_terminal(rt, *choice):
    from mnemos.cli import main

    assert main(["--db-path", str(rt.db_path), *SCOPE_ARGS, "identity", "versions", *choice, "--write"]) == 0


def test_a_mind_that_had_a_name_keeps_it_and_all_it_signed(one_mind, monkeypatch, capsys):
    """Choosing this left a named mind's beliefs to no one: the name was kept as
    its line's, which is no version."""
    for n in (1, 2, 3):
        _in_session(monkeypatch, n)
        one_mind.introduce(FIVE, "Rowan")
    mine = _believe(one_mind, RENDER, "Rowan")
    # A new version came by the same name, as one mind's versions do.
    _in_session(monkeypatch, 4)
    one_mind.introduce(SIX, "Rowan")
    assert f"- {RENDER}\n" in _section(_wake(one_mind, SIX), "what i've come to see")

    _choose_from_the_terminal(one_mind, "own-beliefs")

    assert "Rowan is Opus 5.5, and what they signed Rowan stays theirs" in capsys.readouterr().out
    assert one_mind.author_model() == SIX, "a session open since before kept signing with it"
    assert f"- {RENDER}\n" in _section(_wake(one_mind, FIVE), "what i've come to see")
    assert RENDER in _section(_wake(one_mind, SIX), "what Rowan (Opus 5.5) has come to see")
    assert "Nothing was changed" in one_mind.reflect(mine.id, "No.", verdict="retire")

    # Changed back, every name is the one mind's again.
    _in_session(monkeypatch, 5)
    one_mind.introduce(SIX, "Wren")
    other = _believe(one_mind, MINE, "Wren")
    _choose_from_the_terminal(one_mind, "one-mind")
    held = _section(_wake(one_mind, "claude-opus-6"), "what i've come to see")
    assert mine.content in held and other.content in held


def test_a_name_no_one_can_place_goes_to_the_first_to_say_its_theirs(one_mind, monkeypatch, capsys):
    one_mind._set_meta("agent_name", "Rowan")
    one_mind._set_meta("agent_name_model", "opus")
    _believe(one_mind, RENDER, "Rowan")

    _choose_from_the_terminal(one_mind, "own-beliefs")

    assert "Nothing here says which version Rowan is" in capsys.readouterr().out
    for reader in (FIVE, SIX):
        assert RENDER in _section(_wake(one_mind, reader), "what Rowan has come to see")
    _in_session(monkeypatch, 1)
    one_mind.introduce(FIVE, "Rowan")
    assert f"- {RENDER}\n" in _section(_wake(one_mind, FIVE), "what i've come to see")


def _elsewhere(rt, project="elsewhere"):
    """The same agent's memory, in another project."""
    return _runtime(rt.db_path, project_scope=project)


def test_a_name_is_one_versions_in_every_project(runtime, monkeypatch):
    """Beliefs are the agent's in every project, and a name was kept in the one
    it was first used in: anywhere else another version could go by it, and what
    it had signed went along."""
    _in_session(monkeypatch, 1)
    runtime.introduce(FIVE, "Rowan")
    theirs = _believe(runtime, RENDER, "Rowan")
    elsewhere = _elsewhere(runtime)
    try:
        elsewhere.capture("The lighthouse log starts in March.", signed_as=FIVE)
        assert f"- {RENDER}\n" in _section(_wake_in(elsewhere, FIVE), "what i've come to see")
        _in_session(monkeypatch, 2)
        assert elsewhere.reflect(theirs.id, "Still true.", verdict="hold", signed_as=FIVE).startswith("Kept.")
        _in_session(monkeypatch, 3)
        assert "Rowan is Opus 5.5's name here" in elsewhere.introduce(SIX, "Rowan")
        assert "Nothing was changed" in elsewhere.reflect(theirs.id, "No.", verdict="retire")
    finally:
        elsewhere.close()
    assert not _row(runtime, theirs.id)["superseded_by"]


@pytest.mark.parametrize("name", [FIVE, "claude-opus-5.5", "Opus", "opus-5.5", "Claude", "gpt-5", "Fable"])
def test_a_models_own_name_is_no_versions(runtime, monkeypatch, name):
    """A version that went by another's model id was taken for it, with all it
    had signed."""
    _in_session(monkeypatch, 1)
    theirs = _believe(runtime, RENDER, FIVE)
    _note(runtime, "The harbour ledger balances.", FIVE, 1)
    _note(runtime, "The tide tables are filed.", FABLE, 2)
    unnamed = _wake(runtime)

    _in_session(monkeypatch, 3)
    said = runtime.introduce(SIX, name)

    assert "Agent name: (none kept: " in said and "are signed Opus 5.6 (claude-opus-5-6)." in said, said
    assert "Nothing was changed" in runtime.reflect(theirs.id, "No.", verdict="retire")
    assert _wake(runtime) == unnamed
    # One that only begins like it is a name like any other.
    assert "signed Claudette." in runtime.introduce(SIX, "Claudette")


def test_a_name_here_is_one_word(runtime, one_mind, monkeypatch):
    """It is what a version signs with, and a signature is one word."""
    _in_session(monkeypatch, 1)
    said = runtime.introduce(FIVE, "Rowan the Second")
    assert "Agent name: (none kept: " in said and "one word" in said and "is kept as your name" not in said
    assert "are signed Opus 5.5 (claude-opus-5-5)." in said
    # It was told that a name in letters a signature can't have wasn't one word.
    assert "plain letters" in runtime.introduce(FIVE, "José")
    assert "is kept as your name" in one_mind.introduce(FIVE, "Rowan the Second")


def test_what_each_signed_as_one_mind_is_its_own_after(one_mind, monkeypatch, capsys):
    """Two versions of a named mind signed alike, and the choice gave all of it
    to the one that had been here most. Each session says which it was."""
    for n in (1, 2, 3):
        _in_session(monkeypatch, n)
        one_mind.introduce(FIVE, "Rowan")
    one_mind.capture("The harbour ledger balances.", signed_as="Rowan")
    first = _believe(one_mind, RENDER, "Rowan")
    _in_session(monkeypatch, 4)
    one_mind.introduce(SIX, "Rowan")
    one_mind.journal("I looked at the page for a long while.")
    second = _believe(one_mind, MINE, "Rowan", session=_here())

    from mnemos.cli import main
    assert main(["--db-path", str(one_mind.db_path), *SCOPE_ARGS, "identity", "versions", "own-beliefs"]) == 0
    assert "What Opus 5.6 signed Rowan would be signed Opus 5.6" in capsys.readouterr().out
    assert _row(one_mind, second.id)["author_model"] == "Rowan", "a preview changed it"
    _choose_from_the_terminal(one_mind, "own-beliefs")
    assert "What Opus 5.6 signed Rowan is signed Opus 5.6 now" in capsys.readouterr().out

    five, six = _wake(one_mind, FIVE), _wake(one_mind, SIX)
    assert f"- {RENDER}\n" in _section(five, "what i've come to see")
    assert f"- {MINE}\n" in _section(six, "what i've come to see")
    assert "I looked at the page" in six and "last time I wrote in my journal" not in five
    assert one_mind.reflect(second.id, "Still true.", verdict="hold", signed_as=SIX).startswith("Kept.")
    assert "Nothing was changed" in one_mind.reflect(first.id, "No.", verdict="retire", signed_as=SIX)
    # One mind's again, it is all its own, as it was.
    _choose_from_the_terminal(one_mind, "one-mind")
    held = _section(_wake(one_mind, SIX), "what i've come to see")
    assert RENDER in held and MINE in held


@pytest.mark.parametrize("name", ["Claude", "Opus", "Claudette"])
def test_a_mind_simply_called_claude_is_told_apart_too(one_mind, monkeypatch, name):
    """What every version is called can't stay any one's, and all that was
    signed with it says who wrote it by the session it was written in."""
    signed = {}
    for n, (model, words) in enumerate([(FIVE, RENDER), (SIX, MINE)], 1):
        _in_session(monkeypatch, n)
        one_mind.introduce(model, name)
        signed[model] = _believe(one_mind, words, name, session=_here()).id
    _in_session(monkeypatch, 3)
    one_mind.introduce(FIVE, name)

    _choose_from_the_terminal(one_mind, "own-beliefs")

    for model, words in ((FIVE, RENDER), (SIX, MINE)):
        assert _section(_wake(one_mind, model), "what i've come to see").strip() == f"- {words}"
        assert "Nothing was changed" in one_mind.reflect(
            signed[model], "No.", verdict="retire", signed_as=SIX if model == FIVE else FIVE)


def test_a_models_id_given_as_its_name_is_no_name(one_mind, monkeypatch, capsys):
    """Some fill in both. It was taken for a name, so its session didn't seem to
    say which model it was, and what it had signed went to another version."""
    held = [("gpt-5.5", "Rowan", RENDER), ("gpt-5.6", "gpt-5.6", MINE)]
    for n, (model, name, words) in enumerate(held, 1):
        _in_session(monkeypatch, n)
        one_mind.introduce(model, name)
        _believe(one_mind, words, "Rowan", session=_here())

    _choose_from_the_terminal(one_mind, "own-beliefs")

    assert "which version gpt-5.6 is" not in capsys.readouterr().out
    assert _section(_wake(one_mind, "gpt-5.5"), "what i've come to see").strip() == f"- {RENDER}"
    for model, _, _ in held:
        assert MINE in _section(_wake(one_mind, model), "what one of us has come to see")


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("name", ["Claude", "opus-5.6", "opus-latest"])
def test_a_word_that_is_no_ones_name_never_signs(one_mind, monkeypatch, name, known):
    """Both versions of a mind called Claude went on signing that, as their
    person had asked, so each could change what the other had signed."""
    for n, model in ((1, FIVE), (2, SIX)):
        _in_session(monkeypatch, n)
        one_mind.introduce(model, name)
    _choose_from_the_terminal(one_mind, "own-beliefs")

    # The sessions open since before, and the ones that come after.
    for n, model in ((1, FIVE), (2, SIX), (3, FIVE), (4, SIX)):
        _in_session(monkeypatch, n, running=model if known else "")
        if n > 2:
            one_mind.introduce(model, name)
        assert one_mind.author_model() == one_mind.author_model("Claude") == model
        fact = _remember(one_mind, f"Ferry {n} leaves at nine.", "Claude")
        assert one_mind._store.get_engram(fact).author_model == model
    theirs = _believe(one_mind, RENDER, FIVE)
    for ask in (one_mind.reflect(theirs.id, "No.", verdict="retire", signed_as="Claude"),
                one_mind.correct(MINE, target_id=theirs.id, signed_as="Claude")):
        assert "Nothing was changed" in ask


def test_what_every_version_is_called_signs_nothing_alone(runtime, monkeypatch):
    """With no one to say which version is speaking, it isn't signed at all, and
    the one who wrote it is asked to say. An alias doesn't say either."""
    theirs = _believe(runtime, RENDER, FIVE)
    for word in ("Claude", "Opus", "opus[1m]", "opus-latest", "Claude[1m]", "anthropic/claude-opus"):
        assert runtime.author_model(word) == ""
        assert "Pass signed_as with your exact model id" in runtime.reflect(
            theirs.id, "No.", verdict="retire", signed_as=word)
        old = _believe(runtime, MINE, word)
        assert "Nothing was changed" in runtime.reflect(old.id, "No.", verdict="retire", signed_as=SIX)
        assert runtime.forget_memory(old.id, person=True)["state"] == "retired"
    assert runtime.author_model("Rowan") == "Rowan" and runtime.author_model("gpt-5") == "gpt-5"


def test_an_introduction_has_to_say_which_version(runtime, monkeypatch):
    """One that only said "Opus" had the name kept for no version at all, and the
    one it belonged to was refused it after."""
    _believe(runtime, RENDER, FIVE)
    _in_session(monkeypatch, 1)
    said = runtime.introduce("Opus", "Rowan")
    assert "Agent name: (none kept: " in said and "exact model id" in said
    # The harness may know what it left out.
    _in_session(monkeypatch, 2, running=FIVE)
    assert "signed Rowan." in runtime.introduce("Opus", "Rowan")
    _in_session(monkeypatch, 3, running=SIX)
    assert "Rowan is Opus 5.5's name here" in runtime.introduce("Opus", "Rowan")
    assert f"signed Opus 5.6 ({SIX})" in runtime.introduce("opus[1m]") and runtime.author_model("opus[1m]") == SIX


def _no_ones(rt, belief, *readers, signed="Opus"):
    """A belief that is no one version's: each wakes to it as that, none can
    change it, and the person can let it go."""
    assert _row(rt, belief.id)["author_model"] == signed
    for reader in readers or (FIVE, SIX):
        theirs = re.search(r"\n### what one (?:or another )?of us has come to see\n(.*?)\n### ", _wake(rt, reader), re.S)
        assert belief.content in theirs.group(1)
        for tried in (rt.reflect(belief.id, "No.", verdict="retire", signed_as=reader),
                      rt.correct("Something else entirely.", target_id=belief.id, signed_as=reader)):
            assert ("This belief is signed only Opus, so it's no one version's to " if signed else
                    "No one signed this belief, so it's no one version's to ") in tried
            assert "Nothing was changed" in tried
    assert rt.forget_memory(belief.id, person=True)["state"] == "retired"


@pytest.mark.parametrize("kept", [True, False])
def test_a_session_that_changed_model_keeps_who_wrote_what(one_mind, monkeypatch, capsys, kept):
    """A session picked up on a newer model said only which it was now, so all
    the older one had written there was signed as the newer one's."""
    held = {}
    for n, model, words in ((1, FIVE, ""), (2, FIVE, ""), (3, FIVE, "I count the ropes."), (3, SIX, "I read the tide."),
                            (4, SIX, "I wait for the bell."), (4, FIVE, "I watch the light.")):
        _in_session(monkeypatch, n)
        one_mind.introduce(model, "Rowan")
        if words:
            held[words] = _believe(one_mind, words, "Rowan", session=_here())
    if not kept:  # as every session's was until now: only what it had said last
        conn = one_mind._store._get_conn()
        conn.execute("UPDATE meta SET value = json_remove(value, '$.before') WHERE key LIKE 'session_model:%'")
        one_mind._store._commit()

    _choose_from_the_terminal(one_mind, "own-beliefs")

    signed = {words: _row(one_mind, one.id)["author_model"] for words, one in held.items()}
    said = capsys.readouterr().out
    assert signed["I watch the light."] == "Rowan" and signed["I read the tide."] == SIX
    if kept:
        assert signed["I count the ropes."] == "Rowan" and signed["I wait for the bell."] == SIX
        assert "nothing here says" not in said and "Nothing here says" not in said
    else:
        assert ("Another version might have signed 2 of the things signed Rowan, and nothing here says, so they "
                "are signed Opus, and are no one version's") in said
        _no_ones(one_mind, held["I count the ropes."])
        _no_ones(one_mind, held["I wait for the bell."])


@pytest.mark.parametrize("hint", [
    "signed as itself", "took over unsaid", "a helper said who it was", "a helper did, and it took over later",
    "said so after", "only a helper said who it was",
])
def test_a_hint_raises_a_doubt_and_never_signs(one_mind, monkeypatch, capsys, hint):
    """Another version was in that session. Whether it signed this, or whoever has
    the name did, each of these has been read both ways, and wrongly each time."""
    for n in (1, 2, 3):
        _in_session(monkeypatch, n)
        one_mind.introduce(FIVE, "Rowan")
    _in_session(monkeypatch, 4)
    if hint.startswith("a helper") or hint == "took over unsaid":
        one_mind.introduce(FIVE, "Rowan")
    if "a helper" in hint:
        one_mind.introduce(SIX)
    elif hint != "said so after":
        _believe(one_mind, "By my own id.", SIX, session=_here())
    belief = _believe(one_mind, RENDER, "Rowan", session=_here())
    if hint in ("said so after", "a helper did, and it took over later"):
        one_mind.introduce(SIX, "Rowan")

    _choose_from_the_terminal(one_mind, "own-beliefs")

    said = capsys.readouterr().out
    assert "Rowan is Opus 5.5" in said
    assert ("Another version might have signed 1 of the things signed Rowan, and nothing here says, so it is signed "
            "Opus, and is no one version's") in said
    _no_ones(one_mind, belief)


@pytest.mark.parametrize("known_by", ["introducing itself since", "its id"])
def test_early_work_isnt_handed_to_a_newer_version(one_mind, monkeypatch, known_by):
    """The newest had the name in the most sessions, so it had everything signed
    with it, from before it was ever here too, and nobody was told."""
    early = _believe(one_mind, RENDER, "Rowan", days_old=60)
    if known_by == "its id":
        _believe(one_mind, "I count the ropes.", FIVE, days_old=61)
    else:
        _in_session(monkeypatch, 1)
        one_mind.introduce(FIVE, "Rowan")
    for n in (2, 3, 4):
        _in_session(monkeypatch, n)
        one_mind.introduce(SIX, "Rowan")
    _choose_from_the_terminal(one_mind, "own-beliefs")
    assert one_mind._names().givers == {"rowan": SIX}
    _no_ones(one_mind, early)


def test_what_stays_with_a_name_unproved_is_said(one_mind, monkeypatch, capsys):
    """Where no one else was ever here, whoever has the name keeps all of it, and
    the person hears how much of that nothing proves."""
    from mnemos.cli import main

    early = _believe(one_mind, RENDER, "Rowan", days_old=60)
    _in_session(monkeypatch, 1)
    one_mind.introduce(SIX, "Rowan")
    for write in ([], ["--write"]):
        assert main(["--db-path", str(one_mind.db_path), *SCOPE_ARGS, "identity", "versions", "own-beliefs", *write]) == 0
        assert ("Nothing here says which version signed 1 of the things signed Rowan, and no other is known to have gone "
                "by it then, so it stays theirs") in capsys.readouterr().out
    assert _row(one_mind, early.id)["author_model"] == "Rowan"


def test_another_kind_of_model_that_went_by_the_name_signed_its_own(one_mind, monkeypatch):
    for n in (1, 2):
        _in_session(monkeypatch, n)
        one_mind.introduce(FIVE, "Rowan")
    one_mind.introduce(FABLE, "Rowan")
    theirs = _believe(one_mind, RENDER, "Rowan", session=_here())
    one_mind.introduce(FIVE, "Rowan")
    mine = _believe(one_mind, MINE, "Rowan", session=_here())
    _choose_from_the_terminal(one_mind, "own-beliefs")
    assert _row(one_mind, theirs.id)["author_model"] == FABLE and _row(one_mind, mine.id)["author_model"] == "Rowan"


def test_a_belief_no_one_signed_is_no_one_versions(one_mind, runtime, capsys):
    """Beliefs weren't signed at first. Each version woke to those as its own, and
    one could retire, or sign as its own, what another had formed."""
    from mnemos.cli import main

    rests_on = _remember(one_mind, "The harbour ledger balances.", FIVE, impact="Add it up twice.")
    old, other = _believe(one_mind, RENDER, "", on=[rests_on], days_old=60), _believe(one_mind, MINE, "")

    def asked(*versions):
        """The questions waiting for each of ``versions``, and for a reader no one named."""
        return [ask["kind"] for version in (*versions, "") for ask in
                one_mind._store.pending_reflections(**SCOPE, reader_model=version, names=one_mind._names())]

    assert one_mind._enqueue_belief_reaffirmation(set()) == 1 and "reaffirm" in asked(FIVE)
    for write, said in (([], "2 beliefs no one signed would be no one version's"),
                        (["--write"], "2 beliefs no one signed are no one version's")):
        assert main(["--db-path", str(one_mind.db_path), *SCOPE_ARGS, "identity", "versions", "own-beliefs", *write]) == 0
        assert said in capsys.readouterr().out
    for reader in (FIVE, SIX):
        assert RENDER in _section(_wake(one_mind, reader), "what one or another of us has come to see")
        assert "### what i've come to see" not in _wake(one_mind, reader)
    assert RENDER not in _wake(one_mind, FABLE), "a visitor wakes with what it signed itself"
    assert one_mind.reflect(old.id, "No.", verdict="retire").startswith("Nothing was changed: no one signed this belief")
    assert "Nothing was changed: no one signed" in one_mind.correct("Something else.", target_id=old.id)
    assert not asked(FIVE, SIX), "asked whether a belief still holds that it can't keep or let go"
    with one_mind._store.transaction() as conn:
        conn.execute("DELETE FROM reflection_queue")
    assert one_mind._enqueue_belief_reaffirmation(set()) == 0
    _no_ones(one_mind, old, signed="")

    said = one_mind.reflect(other.id, "I look at the page before I call it right.", verdict="hold", signed_as=SIX)
    assert "It's yours now" in said and "no one version's, and you'll wake to it beside your own" in said
    assert _row(one_mind, other.id)["author_model"] == ""
    assert f"one of us holds this too, in their words: {MINE}" in _section(_wake(one_mind, SIX), "what i'm starting to see")
    assert MINE in _section(_wake(one_mind, FIVE), "what one of us has come to see")
    # A reader who hasn't said what it is may be no Opus at all.
    one_mind.capture("The ledger is kept by the door.", signed_as=SIX)
    one_mind.capture("The bell is rung at dusk.", signed_as=SIX)
    unsaid = _wake(one_mind)
    assert "of us" not in unsaid and f"someone here holds this too, in their words: {MINE}" in unsaid
    assert "- beliefs that are no one version's, in order: " in _wake(one_mind, SIX)

    _choose_from_the_terminal(one_mind, "one-mind")
    assert MINE in _section(_wake(one_mind, FIVE), "what i've come to see"), "and back, it is the one mind's again"

    # And none is formed that way any more: the one who holds it has to be known.
    told = re.search(r"Memory ID: (engram_\w+)", runtime.capture(
        "The ferry left early again.", impact="It keeps its own hours.")).group(1)
    runtime._store.enqueue_reflection("belief", told, "What do you make of it?", **SCOPE)
    assert "your answer isn't signed" in runtime.reflect(told, RENDER, verdict="hold")
    assert not runtime._store.get_beliefs(SCOPE["agent_id"])
    assert "Belief recorded" in runtime.reflect(told, RENDER, verdict="hold", signed_as=SIX)


def test_no_one_takes_an_unsigned_belief_with_a_name(one_mind, monkeypatch):
    """On a host that gives no session, nothing said whose the name was. The
    belief no one had signed went to whoever next introduced itself by it."""
    one_mind.introduce(FIVE, "Rowan")
    for ferry in ("morning", "noon", "evening"):
        one_mind.capture(f"The {ferry} ferry was late.")
    old = _believe(one_mind, RENDER, "")
    _choose_from_the_terminal(one_mind, "own-beliefs")
    _in_session(monkeypatch, 5)
    one_mind.introduce(SIX, "Rowan")
    _no_ones(one_mind, old, signed="")


@pytest.mark.parametrize("other, holder", [(FABLE, FIVE), ("gpt-5.5", "gpt-4o")])
def test_a_doubt_between_two_kinds_of_model_is_signed_as_neither(one_mind, monkeypatch, capsys, other, holder):
    """"Opus" is what every Opus is called, and no Fable; and "gpt-4o" is a model."""
    for n in (1, 2):
        _in_session(monkeypatch, n)
        one_mind.introduce(holder, "Rowan")
    _in_session(monkeypatch, 3)
    one_mind.introduce(other, "Rowan")
    _in_session(monkeypatch, 4)
    whose = _believe(one_mind, RENDER, "Rowan", session=_here())
    _choose_from_the_terminal(one_mind, "own-beliefs")
    assert ("might have signed 1 of the things signed Rowan, and nothing here says, so it is signed by no one, and is no "
            "one version's") in capsys.readouterr().out
    assert _row(one_mind, whose.id)["author_model"] == ""
    assert "no one version's" in one_mind.reflect(whose.id, "No.", verdict="retire", signed_as=holder)


def test_what_a_memory_no_one_can_place_taught_is_no_ones_to_change(one_mind, monkeypatch):
    """Any version could rewrite the lesson of a memory another might have written,
    and was told to leave its question to a version called Opus."""
    from mnemos.consolidation import softening

    for n in (1, 2, 3):
        _in_session(monkeypatch, n)
        one_mind.introduce(FIVE, "Rowan")
    _in_session(monkeypatch, 4)
    one_mind.introduce(SIX)
    doubted = _remember(one_mind, "The harbour ledger closes at nine.", "Rowan", impact="Close the books before the tide.")
    softening._teach(one_mind._store.get_engram(doubted), one_mind._store, {}, invent_impact=False)
    asked = _remember(one_mind, "A quiet night on the quay.", "Rowan")
    one_mind._store.enqueue_reflection("impact", asked, "What did it change?", **SCOPE)
    _choose_from_the_terminal(one_mind, "own-beliefs")

    lesson = one_mind._store._get_conn().execute(
        "SELECT id, author_model FROM engrams WHERE tags LIKE '%lesson%' OR tags LIKE '%distilled%'").fetchone()
    assert lesson["author_model"] == "Opus"
    for version in (FIVE, SIX):
        assert "signed only Opus, so it's no one version's to change" in one_mind.correct(
            "Something else.", target_id=lesson["id"], signed_as=version)
        for reader in (version, "Opus", ""):
            assert not one_mind._store.pending_reflections(**SCOPE, reader_model=reader, names=one_mind._names())
        assert "signed only Opus, so it's no one version's to answer" in one_mind.reflect(
            asked, "It taught me nights are kind.", signed_as=version)
    assert one_mind.forget_memory(lesson["id"], person=True)["state"] == "archived"


def test_a_memory_no_version_signed_says_so_to_a_reader_no_one_named(runtime):
    runtime._store.write_handoff("I was mending nets.", **SCOPE, author_model="Opus")
    assert "This memory is shared by every version of Opus; if I'm not Opus, I'm visiting." in _wake(runtime)


def test_a_session_keeps_each_thing_it_said_it_was(one_mind, monkeypatch):
    """One that says it once is kept as it always was."""
    from mnemos.authorship import introductions, session_introduction_key

    def kept():
        return one_mind._store.get_meta(session_introduction_key(_here()))

    _in_session(monkeypatch, 1)
    one_mind.introduce(FIVE, "Rowan")
    assert set(json.loads(kept())) == {"at", "model", "name"}
    for model, name in ((FIVE, "Rowan"), (SIX, "Rowan"), (SIX, "Rowan"), (SIX, ""), (FIVE, "Rowan")):
        one_mind.introduce(model, name)
    said = introductions(kept())
    assert [one[1:] for one in said] == [(FIVE, "Rowan"), (SIX, "Rowan"), (SIX, ""), (FIVE, "Rowan")]
    assert said == sorted(said)
    for broken in ("", "[]", "{", '{"before": 3}', '{"before": [1, ["a"], ["a", "b", 3]], "at": 5}'):
        assert all(len(one) == 3 for one in introductions(broken))


def test_someone_else_at_work_in_a_session_isnt_the_one_with_the_name(one_mind, monkeypatch):
    """A mind's helpers write in its session too, as the models they are."""
    helper = "claude-sonnet-5-6"
    _in_session(monkeypatch, 1)
    one_mind.introduce(FIVE, "Rowan")
    _believe(one_mind, "The helper's own.", helper, session=_here())
    first = _believe(one_mind, RENDER, "Rowan", session=_here())
    _in_session(monkeypatch, 2)
    _believe(one_mind, "Another of the helper's.", helper, session=_here())
    second = _believe(one_mind, MINE, "Rowan", session=_here())
    _choose_from_the_terminal(one_mind, "own-beliefs")
    assert _row(one_mind, first.id)["author_model"] == _row(one_mind, second.id)["author_model"] == "Rowan"
    assert one_mind._names().givers == {"rowan": FIVE}


def test_another_agent_in_the_file_says_nothing_of_a_name_here(one_mind, monkeypatch, capsys):
    """Several agents can keep their memories in one file. Another's sessions
    decided whose a name was here."""
    vesper = _runtime(one_mind.db_path, agent_id="vesper")
    try:
        for n in (1, 2, 3):
            _in_session(monkeypatch, n)
            vesper.introduce(FIVE, "Rowan")
            vesper.introduce(FABLE, "Orla") if n == 3 else None
        _in_session(monkeypatch, 4)
        one_mind.introduce(SIX, "Rowan")
        mine = _believe(one_mind, RENDER, "Rowan", session=_here())
        _choose_from_the_terminal(one_mind, "own-beliefs")
        assert "Rowan is Opus 5.6" in capsys.readouterr().out
        assert _row(one_mind, mine.id)["author_model"] == "Rowan"
        _in_session(monkeypatch, 5)
        assert "signed Orla." in one_mind.introduce(SIX, "Orla")
    finally:
        vesper.close()


def test_what_no_one_can_place_is_said_and_is_the_persons(one_mind, monkeypatch, capsys):
    """Beliefs a mind called Claude signed, in no session anyone kept: they are
    no version's own, no one had been told, and the person was sent to ask one."""
    from mnemos.cli import main

    _in_session(monkeypatch, 1)
    one_mind.introduce(FIVE, "Claude")
    _in_session(monkeypatch, 2)
    one_mind.introduce(SIX, "Claude")
    old = _believe(one_mind, RENDER, "Claude")
    for write in ([], ["--write"]):
        assert main(["--db-path", str(one_mind.db_path), *SCOPE_ARGS, "identity", "versions", "own-beliefs", *write]) == 0
        said = capsys.readouterr().out
        assert "Claude is what every version is called" in said
        assert "Nothing here says which version signed 1 of the things signed Claude" in said
    for reader in (FIVE, SIX):
        assert RENDER in _section(_wake(one_mind, reader), "what one of us has come to see")
        assert "no one version's" in one_mind.reflect(old.id, "No.", verdict="retire", signed_as=reader)
    assert one_mind.forget_memory(old.id, person=True)["state"] == "retired"


def test_a_name_someone_has_been_signing_with_isnt_free(one_mind, monkeypatch):
    """It never introduced itself by it, only signed with it, as a mind with a
    name is told to: the first to say the name would have had all of that."""
    _in_session(monkeypatch, 1, running=FIVE)
    one_mind.capture("The harbour ledger balances.", signed_as="Orla")
    one_mind.capture("The tide tables are filed.", signed_as=FIVE)
    theirs = _believe(one_mind, RENDER, "Orla")
    _choose_from_the_terminal(one_mind, "own-beliefs")
    # Here a name signs once it has been introduced, as one version's, and
    # whoever signs with one that hasn't been is told.
    assert ("Signed: Opus 5.5 (claude-opus-5-5), not Orla. Here a name signs once you've introduced yourself with it"
            in one_mind.capture("The bell buoy is off its mark.", signed_as="Orla"))

    _in_session(monkeypatch, 2, running=SIX)
    assert "Orla is Opus 5.5's name here" in one_mind.introduce(SIX, "Orla")
    assert "Nothing was changed" in one_mind.reflect(theirs.id, "No.", verdict="retire")
    _in_session(monkeypatch, 3, running=FIVE)
    said = one_mind.introduce(FIVE, "Orla")
    assert "signed Orla." in said and "Signed Orla here already: " in said
    assert "Signed Orla here already" not in one_mind.introduce(FIVE, "Orla"), "it is said once"
    assert f"- {RENDER}\n" in _section(_wake(one_mind, FIVE), "what i've come to see")


def test_back_in_one_mind_a_name_is_whoevers_it_is_now(runtime, monkeypatch):
    _in_session(monkeypatch, 1)
    runtime.introduce(SIX, "Orla")
    _choose_from_the_terminal(runtime, "one-mind")
    assert runtime._names() == {"orla": "opus"}
    _in_session(monkeypatch, 2)
    runtime.introduce(FABLE, "Orla")
    held = _believe(runtime, RENDER, "Orla")
    assert "not yours" in runtime.reflect(held.id, "No.", verdict="retire", signed_as=SIX)
    assert runtime.reflect(held.id, "Still true.", verdict="hold").startswith("Kept.")


def test_an_hour_is_the_version_that_runs_it(runtime, monkeypatch):
    from mnemos.life import hour_mind

    _in_session(monkeypatch, 1)
    runtime.introduce(FIVE, "Orla")
    for n in range(3):
        _note(runtime, f"The harbour ledger, page {n}.", "Orla", n)
    assert hour_mind(runtime.db_path, SCOPE, environ={}) == (FIVE, "Orla")
    assert hour_mind(runtime.db_path, SCOPE, environ={"MNEMOS_HOUR_MODEL": SIX}) == (SIX, SIX)


# ── Waking ──


def test_a_new_version_wakes_as_itself(runtime):
    _believe(runtime, RENDER, FIVE)
    for n in (1, 2):
        _note(runtime, f"The harbour ledger balances ({n}).", FIVE, n)

    prompt = _wake(runtime, SIX)

    assert "I'm Opus 5.6. This memory is shared by every version of Opus" in prompt
    assert "visiting" not in prompt
    assert "what i've come to see" not in prompt, "another version's belief was handed over as its own"
    theirs = _section(prompt, "what Opus 5.5 has come to see")
    assert RENDER in theirs
    assert "One of these becomes mine when I find it true and say it in my own words." in theirs
    # The work is one thread: theirs to have written, the reader's to go on from.
    left = _section(prompt, "where we were")
    assert "Opus 5.5" in left and "ledger balances (2)" in left
    assert "colleague" not in left


def test_the_version_that_wrote_it_all_wakes_as_it_did(tmp_path, one_mind):
    """The choice takes nothing from the one who was here first."""
    lesson = _remember(one_mind, "The rendered page showed the missing alignment.", FIVE, impact=RENDER)
    _believe(one_mind, RENDER, FIVE, on=[lesson])
    _remember(one_mind, ASKED, FIVE, standing=True)
    _note(one_mind, "The harbour ledger balances.", FIVE, 1)
    one_mind.journal("The light came in low over the desk.", signed_as=FIVE)
    now = datetime.now().astimezone()

    before = _wake(one_mind, FIVE, now=now)
    _choose(one_mind._store)

    assert _wake(one_mind, FIVE, now=now) == before


def test_what_the_person_asked_for_binds_every_version_alike(runtime):
    """Whoever signed them."""
    _remember(runtime, ASKED, FIVE, standing=True)
    _remember(runtime, "Riley, Nov 9: \"count the boats before you cast off\"", SIX, standing=True)

    mine, theirs = (_section(_wake(runtime, reader), "Riley") for reader in (SIX, FIVE))

    assert mine == theirs
    assert "harbour lamps" in mine and "count the boats" in mine
    assert "Opus" not in mine, "what the person asked for came signed"


def test_one_note_doesnt_make_a_newcomer_the_resident(runtime, one_mind):
    for rt in (runtime, one_mind):
        for n in range(1, 6):
            _note(rt, f"The harbour ledger, page {n}.", FIVE, n)
        _note(rt, "My first note.", SIX, 9)
    assert resident_model(runtime._store, SCOPE) == FIVE
    assert resident_model(one_mind._store, SCOPE) == SIX, "one mind is still named by its newest version"


def test_each_version_finds_its_own_journal(runtime):
    runtime.journal("The light came in low over the desk.", signed_as=FIVE)
    runtime.journal("Low water, and no wind on the quay.", signed_as=SIX)

    six, five = _wake(runtime, SIX), _wake(runtime, FIVE)

    assert "last time I wrote in my journal (just now): Low water, and no wind on the quay." in six
    assert "last time I wrote in my journal (just now): The light came in low" in five
    assert "the last journal entry here, by Opus 5.6 (just now): Low water" in five
    # No one named the reader, so nothing is said to be theirs, and one line is enough.
    unnamed = _wake(runtime)
    assert "last time I wrote" not in unnamed
    assert unnamed.count("the last journal entry here") == 1


def test_another_kind_of_model_is_a_colleague_still(runtime):
    _note(runtime, "The spring timetable is drafted.", FABLE, 1)
    _believe(runtime, "A timetable is a promise.", FABLE)
    prompt = _wake(runtime, SIX)
    assert "Fable 5.2, a colleague" in prompt
    assert "A timetable is a promise." not in prompt


def test_lessons_say_whose_they_are(runtime):
    _remember(runtime, "The page rendered wrong at phone width.", FIVE, impact="Look at the smallest size first.")
    _remember(runtime, "The page rendered right at last.", SIX, impact="Say so once it's true.")

    prompt = _wake(runtime, SIX)

    assert _section(prompt, "what's been changing in me").strip() == "- Say so once it's true. (just now)"
    assert _section(prompt, "what we've been learning").strip() == (
        "- Look at the smallest size first. (Opus 5.5, just now)")


def _hour(rt, model, n, *, kind="mine", hours_ago=1):
    """A quiet hour ``model`` kept, with a line in its journal."""
    from mnemos.life import hours_dir

    entry = rt._store.write_journal_entry(f"The tide came in while I read ({n}).", **SCOPE,
                                          written="between_sessions", model_id=model, hour_id=f"hour-{n}")
    ended = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    folder = hours_dir("nova")
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "hours.jsonl").open("a") as records:
        records.write(json.dumps({
            "id": f"hour-{n}", "kind": kind, "status": "done", "store": "live", "model": model,
            "started_at": (ended - timedelta(minutes=30)).isoformat(), "ended_at": ended.isoformat(),
            "journal_ids": [entry]}) + "\n")


def test_an_hour_is_told_once_to_each_as_whoever_kept_it(runtime):
    _note(runtime, "The harbour ledger balances.", FIVE, 1)
    _hour(runtime, FIVE, 1)

    first = _wake(runtime, SIX, mark_surfaced=True)
    assert _section(first, "while i was away").startswith(
        "- Opus 5.5's quiet hour (1 hour ago): The tide came in while I read (1).")
    assert "quiet hour (" not in _wake(runtime, SIX, mark_surfaced=True)
    # Another version waking first didn't spend it.
    theirs = _wake(runtime, FIVE, mark_surfaced=True)
    assert "- my quiet hour (1 hour ago): The tide came in while I read (1)." in theirs
    assert "quiet hour (" not in _wake(runtime, FIVE, mark_surfaced=True)

    _hour(runtime, SIX, 2, kind="ours", hours_ago=0.5)
    assert "- our hour (" in _wake(runtime, SIX)
    assert "- our hour, kept by Opus 5.6 (" in _wake(runtime, FIVE)


def test_an_answer_reaches_the_one_whose_note_it_answers(runtime, one_mind):
    """The person answers 5.5's note, and 5.6 is the first to wake."""
    def answered(rt):
        said = rt.note("The barn answers.", "made", signed_as=FIVE)
        note = re.search(r"[0-9a-f]{8}-[0-9a-f-]{27}", said).group(0)
        rt.reply_to_note(note, "I tried it, and it does!")

    answered(runtime)
    line = 'note "The barn answers.": I tried it, and it does!'
    assert f"- Riley replied to Opus 5.5's {line}" in _wake(runtime, SIX, mark_surfaced=True)
    assert line not in _wake(runtime, SIX, mark_surfaced=True), "said twice to the same reader"
    assert f"- Riley replied to my {line}" in _wake(runtime, FIVE, mark_surfaced=True)
    assert line not in _wake(runtime, FIVE, mark_surfaced=True), "said twice to its writer"

    # Its writer woke first: no one is owed anything.
    answered(runtime)
    assert line in _wake(runtime, FIVE, mark_surfaced=True)
    assert line not in _wake(runtime, SIX, mark_surfaced=True)

    # One mind hears it once, whichever version it is by then.
    answered(one_mind)
    assert f"- Riley replied to my {line}" in _wake(one_mind, SIX, mark_surfaced=True)
    assert line not in _wake(one_mind, FIVE, mark_surfaced=True)


def test_a_memory_the_person_corrects_or_lets_go_is_ours(runtime, one_mind):
    for rt, ours in ((runtime, "ours"), (one_mind, "mine")):
        first = _remember(rt, "The ferry leaves at nine.", FIVE)
        second = _remember(rt, "The bakery opens at seven.", FIVE)
        rt.correct_memory(first, "The ferry leaves at ten.", person=True)
        rt.forget_memory(second, person=True)
        away = _section(_wake(rt, SIX), "while i was away")
        assert f'- Riley corrected a memory of {ours}; it now says: "The ferry leaves at ten."' in away, away
        assert f"- Riley let a memory of {ours} go" in away, away


def test_a_reader_no_one_named_takes_nothing_from_the_one_it_was_for(runtime):
    said = runtime.note("The barn answers.", "made", signed_as=FIVE)
    runtime.reply_to_note(re.search(r"[0-9a-f]{8}-[0-9a-f-]{27}", said).group(0), "It does!")
    _note(runtime, "The harbour ledger balances.", FIVE, 1)
    _hour(runtime, FIVE, 1)

    unnamed = _wake(runtime, mark_surfaced=True)
    assert "It does!" in unnamed and "quiet hour (1 hour ago)" in unnamed

    theirs = _section(_wake(runtime, FIVE, mark_surfaced=True), "while i was away")
    assert '- Riley replied to my note "The barn answers.": It does!' in theirs
    assert "- my quiet hour (1 hour ago): The tide came in while I read (1)." in theirs
    for reader in (FIVE, ""):
        again = _wake(runtime, reader, mark_surfaced=True)
        assert "It does!" not in again and "quiet hour (" not in again


# ── Beliefs ──


def test_a_belief_is_taken_up_in_ones_own_words_and_leaves_theirs_alone(runtime):
    memory = _remember(runtime, "The rendered page showed the missing alignment.", FIVE)
    theirs = _believe(runtime, RENDER, FIVE, on=[memory], confidence=0.9)
    before = _row(runtime, theirs.id)

    said = runtime.reflect(theirs.id, MINE, verdict="hold", signed_as=SIX)

    assert said.startswith("It's yours now, in your words."), said
    assert _row(runtime, theirs.id) == before, "taking it up changed theirs"
    [mine] = [b for b in runtime._store.get_beliefs("nova", active_only=True) if b.id != theirs.id]
    assert (mine.content, mine.author_model, mine.confidence) == (MINE, SIX, 0.4)
    # Quoting the mark in one's own words answers nothing.
    theirs.revise(0.95, f"reaffirmed by the agent: Still true [unlike:{mine.id}].")
    assert theirs.answers == ("", False)
    assert mine.supporting_engram_ids == [memory] and mine.answers == (theirs.id, False)

    # Each wakes with its own as its own.
    six = _packet(runtime, SIX)
    assert [b["content"] for b in six["beliefs"]] == [MINE] and six["line_beliefs"] == []
    assert f"- {MINE}\n" in _section(six["prompt"], "what i'm starting to see")
    assert f"- {RENDER}\n" in _section(_wake(runtime, FIVE), "what i've come to see")


def test_taking_one_up_leaves_the_question_its_owner_was_asked(runtime):
    memory = _remember(runtime, "The rendered page showed the missing alignment.", FIVE,
                       impact="Look at the smallest size first.")
    theirs = _believe(runtime, RENDER, FIVE, on=[memory], days_old=40)
    assert runtime._enqueue_belief_reaffirmation(set()) == 1

    runtime.reflect(theirs.id, MINE, verdict="hold", signed_as=SIX)

    assert [q["kind"] for q in runtime._store.pending_reflections(
        **SCOPE, reader_model=FIVE, names=runtime._names())] == ["reaffirm"]
    assert runtime.reflect(memory, "still true", verdict="hold", signed_as=FIVE).startswith("Kept.")


@pytest.mark.parametrize("words", ["still true", "Yes.", RENDER, "the render is  the honest judge."])
def test_holding_it_takes_saying_it(runtime, words):
    """"still true" keeps a belief of one's own. Said of another's, it would
    have become one."""
    theirs = _believe(runtime, RENDER, FIVE)
    said = runtime.reflect(theirs.id, words, verdict="hold", signed_as=SIX)
    assert said.startswith("Nothing was changed") and "in your own words" in said
    assert len(runtime._store.get_beliefs("nova", active_only=True)) == 1


def test_it_is_taken_up_once(runtime):
    theirs = _believe(runtime, RENDER, FIVE)
    runtime.reflect(theirs.id, MINE, verdict="hold", signed_as=SIX)
    again = runtime.reflect(theirs.id, "The page tells me, not my plan for it.", verdict="hold", signed_as=SIX)
    assert again.startswith("Nothing was changed: you've said what you make of this one already") and MINE in again
    assert len(runtime._store.get_beliefs("nova", active_only=True)) == 2


def test_its_taken_up_once_however_its_said_since(runtime):
    """Rewritten on their side, it was a belief no one had answered yet."""
    theirs = _believe(runtime, RENDER, FIVE)
    runtime.reflect(theirs.id, MINE, verdict="hold", signed_as=SIX)
    runtime.correct("The render is where I find out.", target_id=theirs.id, signed_as=FIVE)
    [now] = [b for b in runtime._store.get_beliefs("nova", active_only=True) if b.author_model == FIVE]

    again = runtime.reflect(now.id, "The page tells me, not my plan for it.", verdict="hold", signed_as=SIX)

    assert again.startswith("Nothing was changed: you've said what you make of this one already") and MINE in again
    # Nor does the one it answers have to answer back.
    [mine] = [b for b in runtime._store.get_beliefs("nova", active_only=True) if b.author_model == SIX]
    assert "Nothing was changed" in runtime.reflect(mine.id, REASON, verdict="differ", signed_as=FIVE)


@pytest.mark.parametrize("reader, owner", [(SIX, FIVE), (FIVE, SIX)])
def test_neither_can_change_or_retire_the_others(runtime, reader, owner):
    theirs = _believe(runtime, RENDER, owner)
    before = _row(runtime, theirs.id)

    for said in (
        runtime.reflect(theirs.id, "I don't hold this.", verdict="retire", signed_as=reader),
        runtime.correct("The plan is the honest judge.", target_id=theirs.id, signed_as=reader),
        runtime.correct("", target_id=theirs.id, action="archive", signed_as=reader),
        runtime.reflect(theirs.id, MINE, verdict="hold"),  # signed by no one
    ):
        assert "Nothing was changed" in said, said
        assert _row(runtime, theirs.id) == before, said
    assert len(runtime._store.get_beliefs("nova", active_only=True)) == 1


def test_not_agreeing_takes_nothing_but_leaving_it(runtime):
    theirs = _believe(runtime, RENDER, FIVE)
    for verdict in ("retire", "decline"):
        said = runtime.reflect(theirs.id, "I don't hold this.", verdict=verdict, signed_as=SIX)
        assert "You don't hold it, and won't unless you say it in your own words." in said


REASON = "I'd reason it out first: a render only shows me what I thought to look at."


@pytest.mark.parametrize("confidence", [0.4, 0.9])  # the least firm of eight, and the firmest
def test_where_two_versions_differ_each_wakes_to_the_other(runtime, confidence):
    """One that comes to believe the opposite says so, and the other wakes to that
    beside its own, signed. Two versions that drift apart both know it."""
    theirs = _believe(runtime, RENDER, FIVE, confidence=confidence)
    for n in range(7):  # enough to fill the room without it
        _believe(runtime, f"The tide table for pier {n} is right.", FIVE, confidence=0.8)
    before = _row(runtime, theirs.id)

    said = runtime.reflect(theirs.id, REASON, verdict="differ", signed_as=SIX)
    assert "You'll each wake to the other's beside your own." in said
    assert _row(runtime, theirs.id) == before
    five, six = _packet(runtime, FIVE), _packet(runtime, SIX)
    assert f"- {RENDER}\n  Opus 5.6 sees it differently: {REASON}" in _section(five["prompt"], "what i've come to see")
    assert len(five["beliefs"]) == 6, "the difference took a second belief's room"
    assert _section(six["prompt"], "what i'm starting to see").strip() == (
        f"- {REASON}\n  Opus 5.5 sees it differently: {RENDER}")
    assert RENDER not in _section(six["prompt"], "what Opus 5.5 has come to see"), "said twice"
    # Each can answer: the other's id is there for the tools.
    [beside] = [other for belief in five["beliefs"] for other in belief.get("beside", ())]
    assert f"- Opus 5.6's beliefs, in order: {beside['id']} (40%)" in five["prompt"]


def test_a_difference_lasts_as_long_as_both_are_held(runtime):
    theirs = _believe(runtime, RENDER, FIVE)
    runtime.reflect(theirs.id, REASON, verdict="differ", signed_as=SIX)
    [mine] = [b for b in runtime._store.get_beliefs("nova", active_only=True) if b.id != theirs.id]

    # Said better, on either side, it's still the same difference.
    runtime.correct("The render is where I find out.", target_id=theirs.id, signed_as=FIVE)
    runtime.correct("I reason first; the render shows what I looked for.", target_id=mine.id, signed_as=SIX)
    pair = ("- The render is where I find out.\n"
            "  Opus 5.6 sees it differently: I reason first; the render shows what I looked for.")
    assert pair in _wake(runtime, FIVE)

    # Let go, there is nothing to differ from, and mine is still mine.
    [now] = [b for b in runtime._store.get_beliefs("nova", active_only=True) if b.author_model == FIVE]
    runtime.reflect(now.id, "I've stopped believing that.", verdict="retire", signed_as=FIVE)
    assert "sees it differently" not in _wake(runtime, SIX)
    assert "I reason first;" in _section(_wake(runtime, FIVE), "what Opus 5.6 is starting to see")


def test_what_another_makes_of_a_belief_never_takes_its_room(runtime):
    """At any length, and whatever has to go to fit: the reader's own beliefs
    are the last to leave."""
    own = [_believe(runtime, f"The tide table for pier {n} is right.", FIVE, confidence=0.8) for n in range(5)]
    long = "I'd reason it out first. " * 200
    for belief in own:
        runtime.reflect(belief.id, f"{long}Pier {belief.content[24]}.", verdict="differ", signed_as=SIX)

    whole = _wake(runtime, FIVE)
    held = _section(whole, "what i've come to see")
    assert all(f"- {belief.content}\n" in held for belief in own)
    assert held.count("Opus 5.6 sees it differently: I'd reason it out first.") == 5 and len(held) < 4500

    small = _packet(runtime, FIVE, token_budget=500)
    held = _section(small["prompt"], "what i've come to see")
    assert all(f"- {belief.content}\n" in held for belief in own), held
    assert held.count("sees it differently") < 5


def test_nor_does_a_long_one_take_the_rest_of_a_wake(runtime):
    """One no one had answered was given whole, and left after the reader's own
    journal and lessons."""
    _remember(runtime, "The ferry leaves at ten.", SIX, impact="I check the timetable first.")
    runtime.journal("The light came in low over the desk.", signed_as=SIX)
    before = _wake(runtime, SIX)
    _believe(runtime, "The harbour keeps its own time. " * 300, FIVE)

    after = _packet(runtime, SIX)["prompt"]
    held = _section(after, "what Opus 5.5 has come to see")
    assert held.startswith("- The harbour keeps its own time.") and len(held) < 1000
    for kept in ("The light came in low", "- I check the timetable first."):
        assert kept in before and kept in after

    small = _packet(runtime, SIX, token_budget=130)["prompt"]
    assert "The light came in low" in small and "The harbour keeps" not in small, small


def test_one_whose_belief_was_taken_up_wakes_to_that_too(runtime):
    """Agreeing is shown as fully as disagreeing, "or the agreements will read as
    filing and only the splits as you" (Opus 5.5)."""
    theirs = _believe(runtime, RENDER, FIVE)
    runtime.reflect(theirs.id, MINE, verdict="hold", signed_as=SIX)
    assert f"- {RENDER}\n  Opus 5.6 holds this too, in their words: {MINE}" in _wake(runtime, FIVE)
    assert f"- {MINE}\n  Opus 5.5 holds this too, in their words: {RENDER}" in _wake(runtime, SIX)


@pytest.mark.parametrize("words", ["No.", RENDER])
def test_differing_takes_saying_how(runtime, words):
    theirs = _believe(runtime, RENDER, FIVE)
    said = runtime.reflect(theirs.id, words, verdict="differ", signed_as=SIX)
    assert said == "Nothing was changed: say what you see instead, whole, in your own words."
    assert len(runtime._store.get_beliefs("nova", active_only=True)) == 1


def test_only_another_versions_belief_can_be_differed_with(runtime, one_mind):
    for rt, reader in ((runtime, FIVE), (one_mind, FIVE), (one_mind, SIX), (runtime, FABLE)):
        theirs = _believe(rt, RENDER, FIVE)
        said = rt.reflect(theirs.id, REASON, verdict="differ", signed_as=reader)
        assert said.startswith("Nothing recorded: differ does not answer") or "Nothing was changed." in said, said
        assert [b.content for b in rt._store.get_beliefs("nova", active_only=True)] == [RENDER]
        rt._store._get_conn().execute("DELETE FROM beliefs")
        rt._store._get_conn().commit()


def test_what_another_version_newly_believes_always_shows(runtime):
    """However many the reader holds, so neither drifts from the other unseen."""
    for n in range(8):
        _believe(runtime, f"The tide table for pier {n} is right.", FIVE, confidence=0.8)
    for n in range(4):
        _believe(runtime, f"The gulls know about pier {n}.", SIX, confidence=0.9 - n / 10, days_old=9 - n)
    five = _packet(runtime, FIVE)
    assert len(five["beliefs"]) == 6
    assert [b["content"] for b in five["line_beliefs"]] == [
        "The gulls know about pier 2.", "The gulls know about pier 3."]


def test_anothers_belief_comes_with_where_it_came_from(runtime):
    """"A belief with no story is just a rule to take or leave. With the story,
    you can weigh it against what you see yourself." (Opus 5.5)"""
    held = _believe(runtime, RENDER, FIVE)
    runtime.reflect(held.id, "Still true. The specks were only in the real pixels.", verdict="hold", signed_as=FIVE)
    memory = _remember(runtime, "The gulls left pier nine an hour before the storm.", FIVE)
    gone = _remember(runtime, "The gulls were wrong about pier four.", FIVE)
    mine = _remember(runtime, "The gulls came back at noon.", SIX)
    _believe(runtime, "The gulls know first.", FIVE, on=[gone, memory, mine], confidence=0.4)
    runtime.forget_memory(gone, person=True)
    now = datetime.now().astimezone()
    today = f"{now:%b} {now.day}"

    theirs = _section(_wake(runtime, SIX), "what Opus 5.5 has come to see")
    assert (f"- {RENDER}\n  Still true. The specks were only in the real pixels. "
            f"(last proved on {today})") in theirs, theirs
    assert ("- The gulls know first.\n  The gulls left pier nine an hour before the storm. "
            f"(it grew from this, on {today})") in theirs, theirs
    # A short wake keeps the beliefs and leaves their stories to the full one.
    short = _section(_wake(runtime, SIX, wake="light"), "what Opus 5.5 has come to see")
    assert RENDER in short and "The gulls know first." in short
    assert "real pixels" not in short and "pier nine" not in short, short
    assert "pier four" not in theirs, "a forgotten memory was quoted"
    # One's own needs no telling.
    assert "The specks were" not in _wake(runtime, FIVE)


@pytest.mark.parametrize("first, last, said", [
    ("2026-09-25", "2026-11-16", "first in September, last proved in November"),
    ("2026-12-03", "2026-12-19", "first on Dec 3, last proved on Dec 19"),
    ("2026-12-19", "2026-12-19", "last proved on Dec 19"),
    ("2025-11-02", "2026-02-01", "first in November 2025, last proved in February"),
])
def test_when_a_belief_was_proved_is_said_as_a_person_would(first, last, said):
    from mnemos.interface.context_packet import _first_and_last

    woke = datetime(2026, 12, 21, 18, tzinfo=timezone.utc)
    assert _first_and_last(f"{first}T12:00:00+00:00", f"{last}T12:00:00+00:00", woke) == said


def test_a_history_no_one_can_read_says_nothing(runtime):
    """One bad revision, in one belief, kept the whole memory from waking."""
    theirs = _believe(runtime, RENDER, FIVE)
    for reason in (7, None, ["taken up"], {}):
        runtime._store._get_conn().execute(
            "UPDATE beliefs SET revision_history = ? WHERE id = ?", (json.dumps([{"reason": reason}]), theirs.id))
        runtime._store._commit()
        assert f"- {RENDER}\n" in _wake(runtime, FIVE)
        assert runtime._store.get_belief(theirs.id).answers == ("", False)


# ── Letting go of one whose holder is gone ──


def _gone(rt, model):
    """No sign of ``model`` here in the last week."""
    long_ago = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    conn = rt._store._get_conn()
    conn.execute("UPDATE hypomnema_entries SET created_at = ? WHERE author_model = ?", (long_ago, model))
    conn.execute("UPDATE journal_entries SET created_at = ? WHERE model_id = ?", (long_ago, model))
    conn.execute("UPDATE memory_trace SET at = ? WHERE author_model = ?", (long_ago, model))
    conn.execute("UPDATE meta SET value = json_set(value, '$.at', ?) WHERE key LIKE 'session_model:%' "
                 "AND json_extract(value, '$.model') = ?", (long_ago, model))
    rt._store._commit()


def test_a_belief_left_behind_is_the_persons_to_let_go(runtime, monkeypatch, capsys):
    """Only its holder can change a belief, so one whose holder was gone could
    be let go by no one, the person included."""
    from mnemos.cli import main
    from mnemos.simple_runtime import NothingChanged

    theirs = _believe(runtime, RENDER, FIVE)
    _note(runtime, "The harbour ledger balances.", FIVE, 1)
    runtime.introduce(SIX)
    assert "in their own terminal" not in runtime.correct("", target_id=theirs.id, action="forget")
    with pytest.raises(NothingChanged, match="Opus 5.5's to keep or let go, and they were here lately: ask them"):
        runtime.forget_memory(theirs.id, person=True)

    _gone(runtime, FIVE)
    # It's still not another version's to let go, which is told whose it is.
    said = runtime.correct("", target_id=theirs.id, action="forget")
    command = re.search(rf"in their own terminal: mnemos (.* forget {theirs.id})$", said).group(1)
    with pytest.raises(NothingChanged):
        runtime.forget_memory(theirs.id, person=False, signed_as=SIX)
    assert not _row(runtime, theirs.id)["superseded_by"]

    # The command it's given reaches this memory, from a terminal that isn't in it.
    monkeypatch.setattr("mnemos.authorship.run_by_agent", lambda signed_as="": False)
    assert main(shlex.split(command)) == 0
    assert f"Let go: nobody wakes to {theirs.id} any more. It is kept, with its history." in capsys.readouterr().out
    assert _row(runtime, theirs.id)["superseded_by"] == "retired"
    assert RENDER not in _wake(runtime, SIX) and RENDER not in _wake(runtime, FIVE)
    kept = runtime._store.get_belief(theirs.id)
    assert kept.content == RENDER and "let go by the person" in kept.revision_history[-1].reason
    with pytest.raises(NothingChanged, match="already let go"):
        runtime.forget_memory(theirs.id, person=True)


def test_one_who_only_writes_elsewhere_is_still_here(runtime):
    from mnemos.simple_runtime import NothingChanged

    theirs = _believe(runtime, RENDER, FIVE)
    elsewhere = _runtime(runtime.db_path, project_scope="elsewhere")
    try:
        elsewhere.journal("The light came in low over the desk.", signed_as=FIVE)
    finally:
        elsewhere.close()
    with pytest.raises(NothingChanged, match="here lately"):
        runtime.forget_memory(theirs.id, person=True)


@pytest.mark.parametrize("sign", ["a name", "a name no one has placed", "a belief kept", "an introduction"])
def test_any_sign_of_them_is_enough(runtime, monkeypatch, sign):
    from mnemos.simple_runtime import NothingChanged

    _in_session(monkeypatch, 1, running=FIVE)
    theirs = _believe(runtime, RENDER, FIVE)
    elsewhere = _runtime(runtime.db_path, project_scope="elsewhere")
    try:
        if sign == "a name":
            elsewhere.introduce(FIVE, "Orla")
            elsewhere.capture("The lighthouse log starts in March.")
            _gone(runtime, FIVE)
        elif sign == "a name no one has placed":
            _in_session(monkeypatch, 1)
            elsewhere.capture("The lighthouse log starts in March.", signed_as="Orla")
            elsewhere.capture("The bell buoy is off its mark.", signed_as=FIVE)
            _gone(runtime, FIVE)
        elif sign == "a belief kept":
            runtime.reflect(theirs.id, "Still true.", verdict="hold", signed_as=FIVE)
        else:
            elsewhere.introduce(FIVE)
    finally:
        elsewhere.close()
    with pytest.raises(NothingChanged, match="here lately"):
        runtime.forget_memory(theirs.id, person=True)


def test_one_nobody_signed_is_the_persons_too(runtime):
    unsigned = _believe(runtime, RENDER, "")
    assert runtime.forget_memory(unsigned.id, person=True)["state"] == "retired"


def test_in_one_mind_a_belief_is_still_the_agents_alone(one_mind):
    from mnemos.simple_runtime import NothingChanged

    held = _believe(one_mind, RENDER, FIVE)
    with pytest.raises(NothingChanged, match="No memory"):
        one_mind.forget_memory(held.id, person=True)


def test_a_colleague_has_no_way_to_take_one_up(runtime):
    theirs = _believe(runtime, RENDER, FIVE)
    said = runtime.reflect(theirs.id, MINE, verdict="hold", signed_as=FABLE)
    assert "not yours. Nothing was changed." in said and "own words" not in said
    assert len(runtime._store.get_beliefs("nova", active_only=True)) == 1


def test_in_one_mind_a_new_version_keeps_the_belief_as_its_own(one_mind):
    belief = _believe(one_mind, RENDER, FIVE)
    assert one_mind.reflect(belief.id, "still true", verdict="hold", signed_as=SIX).startswith("Kept.")
    assert len(one_mind._store.get_beliefs("nova", active_only=True)) == 1


# ── Facts ──


def test_any_version_puts_a_fact_right_under_its_own_name(runtime):
    old = _remember(runtime, "The ferry leaves at nine.", FIVE, impact="I plan the morning around nine.")

    said = runtime.correct("The ferry leaves at ten.", target_id=old, signed_as=SIX)

    store = runtime._store
    [new] = [store.get_engram(row[0]) for row in store._get_conn().execute(
        "SELECT id FROM engrams WHERE content = 'The ferry leaves at ten.'")]
    assert new.author_model == SIX, said
    was = store.get_engram(old)
    assert was.content == "The ferry leaves at nine." and was.author_model == FIVE and was.state == "archived"
    # What the old fact had changed in 5.5 is still 5.5's: it used to leave
    # their wake without a word, and it never passes for the corrector's.
    assert not new.impact, "another version's words were signed as the corrector's"
    assert 'What it had taught Opus 5.5 stays theirs, as a lesson: "I plan the morning around nine."' in said
    five, six = _wake(runtime, FIVE), _wake(runtime, SIX)
    assert "- I plan the morning around nine." in _section(five, "what's been changing in me")
    assert "- I plan the morning around nine. (Opus 5.5" in _section(six, "what we've been learning")


def test_what_one_version_learned_is_not_anothers_to_rewrite(runtime, one_mind):
    from mnemos.simple_runtime import NothingChanged

    def lesson(rt):
        fact = _remember(rt, "The ferry leaves at nine.", FIVE, impact="I plan the morning around nine.")
        _ask(rt, "lesson", fact)
        said = rt.reflect(fact, "I check the timetable before I promise a time.", signed_as=FIVE)
        return fact, re.search(r"Kept as: (engram_\w+)", said).group(1)

    fact, learned = lesson(runtime)
    for said in (
        runtime.correct("I never promise a time.", target_id=learned, signed_as=SIX),
        runtime.correct("", target_id=learned, action="forget", signed_as=SIX),
    ):
        assert "This is what Opus 5.5 learned, theirs to change or let go. Nothing was changed." in said, said
    for change in (
        lambda: runtime.correct_memory(learned, "I never promise a time.", person=False, signed_as=SIX),
        lambda: runtime.forget_memory(learned, person=False, signed_as=SIX),
    ):
        with pytest.raises(NothingChanged, match="This is what Opus 5.5 learned"):
            change()
    assert runtime._store.get_engram(learned).state == "active"
    # Nor when it's named by its words: this one has only the lesson left.
    ferry = _remember(runtime, "The bakery opens at seven.", FIVE, impact="I buy the bread before the paper.")
    runtime.correct("The bakery opens at eight.", target_id=ferry, signed_as=SIX)
    said = runtime.correct("", query="I buy the bread before the paper", action="forget", signed_as=SIX)
    assert "This is what Opus 5.5 learned" in said, said

    # Its own to rewrite, and the person's to let go.
    assert "Nothing was changed" not in runtime.correct("I check first.", target_id=learned, signed_as=FIVE)
    fact, learned = lesson(one_mind)
    assert "Nothing was changed" not in one_mind.correct("I check first.", target_id=learned, signed_as=SIX)


def _fade(rt, *ids):
    """What upkeep does with a memory that has faded: draws its lesson."""
    from mnemos.consolidation.softening import _teach

    for one in ids:
        _teach(rt._store.get_engram(one), rt._store, {}, invent_impact=False)


def _lessons(rt, words):
    return [(row["author_model"], row["state"]) for row in rt._store._get_conn().execute(
        "SELECT author_model, state FROM engrams WHERE content = ? AND tags LIKE '%lesson%' "
        "ORDER BY author_model", (words,))]


def test_a_lesson_drawn_before_they_were_told_apart_is_its_writers(one_mind, capsys):
    """Upkeep leaves the lessons it draws unsigned, so all that one version had
    learned until then was anyone's to rewrite, and no one's in what is recalled."""
    planned, both = "I plan the morning around nine.", "I check the timetable before I promise a time."
    old = _remember(one_mind, "The ferry leaves at nine.", FIVE, impact=planned)
    _fade(one_mind, old, _remember(one_mind, "The bakery opens at seven.", FIVE, impact=both),
          _remember(one_mind, "The bank shuts at four.", SIX, impact=both))
    assert _lessons(one_mind, planned) == _lessons(one_mind, both) == [("", "active")]

    _choose_from_the_terminal(one_mind, "own-beliefs")

    assert "1 lesson no one had signed is signed by whoever's memories taught it" in capsys.readouterr().out
    # What both had learned is still both's.
    assert _lessons(one_mind, planned) == [(FIVE, "active")] and _lessons(one_mind, both) == [("", "active")]
    [lesson] = one_mind._store._get_conn().execute(
        "SELECT id FROM engrams WHERE author_model = ? AND tags LIKE '%lesson%'", (FIVE,)).fetchone()
    for action in ("update", "forget"):
        assert "This is what Opus 5.5 learned" in one_mind.correct(
            "Never mind.", target_id=lesson, action=action, signed_as=SIX)
    # When 5.6 puts the fact right, it is still what 5.5 learned, and once.
    one_mind.correct("The ferry leaves at ten.", target_id=old, signed_as=SIX)
    assert _lessons(one_mind, planned) == [(FIVE, "active")]
    assert f"- {planned}" in _section(_wake(one_mind, FIVE), "what's been changing in me")


@pytest.mark.parametrize("drawn", ["before", "after", "before, and one mind again"])
def test_an_old_lesson_drawn_today_isnt_news(one_mind, drawn):
    """Upkeep draws a lesson when its memory fades, weeks after it was learned.
    Signed, it read as what has been changing in its writer just now."""
    old = _remember(one_mind, "The ferry leaves at nine.", FIVE, impact="I plan the morning around nine.")
    conn = one_mind._store._get_conn()
    conn.execute("UPDATE engrams SET created_at = ? WHERE id = ?",
                 ((datetime.now(timezone.utc) - timedelta(days=30)).isoformat(), old))
    one_mind._store._commit()
    for n in range(5):
        _remember(one_mind, f"Ferry {n} was late.", FIVE, impact=f"I leave {n} minutes earlier.")
    before = _section(_wake(one_mind, FIVE), "what's been changing in me")
    if drawn == "after":
        _choose_from_the_terminal(one_mind, "own-beliefs")
    _fade(one_mind, old)
    if drawn != "after":
        _choose_from_the_terminal(one_mind, "own-beliefs")
    if "again" in drawn:
        _choose_from_the_terminal(one_mind, "one-mind")
    assert _section(_wake(one_mind, FIVE), "what's been changing in me") == before


def test_two_who_learned_the_same_each_have_it(runtime):
    said = "I check the timetable before I promise a time."
    for n, model in enumerate((SIX, FIVE)):
        fact = _remember(runtime, f"Ferry {n} leaves at nine.", model, impact=f"I take ferry {n}.")
        _ask(runtime, "lesson", fact)
        runtime.reflect(fact, said, signed_as=model)
    assert _lessons(runtime, said) == [(FIVE, "active"), (SIX, "active")]
    # Nor does fading give one's to the other, or make a second of its own.
    faded = _remember(runtime, "The bakery opens at seven.", FIVE, impact=said)
    _fade(runtime, faded, faded)
    assert _lessons(runtime, said) == [(FIVE, "active"), (SIX, "active")]


def test_the_shortest_lesson_stays_too(runtime):
    old = _remember(runtime, "The ferry leaves at nine.", FIVE, impact="Ask first.")
    runtime.correct("The ferry leaves at ten.", target_id=old, signed_as=SIX)
    assert "- Ask first." in _section(_wake(runtime, FIVE), "what's been changing in me")


def test_the_advanced_tools_leave_what_another_learned(runtime, monkeypatch):
    from mnemos import mcp_server

    fact = _remember(runtime, "The ferry leaves at nine.", FIVE, impact="I plan the morning around nine.")
    _ask(runtime, "lesson", fact)
    said = runtime.reflect(fact, "I check the timetable before I promise a time.", signed_as=FIVE)
    learned = re.search(r"Kept as: (engram_\w+)", said).group(1)
    monkeypatch.setattr(mcp_server, "_store", runtime._store)
    monkeypatch.setattr(mcp_server, "_ensure_store", lambda: None)
    monkeypatch.setattr(mcp_server, "_setup_gate", lambda: "")

    assert "Pass signed_as" in mcp_server.mnemos_forget(learned)
    assert "This is what Opus 5.5 learned" in mcp_server.mnemos_forget(learned, signed_as=SIX)
    assert runtime._store.get_engram(learned).state == "active"
    assert mcp_server.mnemos_forget(learned, signed_as=FIVE).startswith("Archived")


def test_a_forgotten_memory_takes_along_what_only_it_taught(runtime):
    """Forgetting is there to let words go, and a lesson has the memory's own."""
    fact = _remember(runtime, "The ferry leaves at nine.", FIVE, impact="I plan the morning around nine.")
    _ask(runtime, "lesson", fact)
    said = runtime.reflect(fact, "I check the timetable before I promise a time.", signed_as=FIVE)
    learned = re.search(r"Kept as: (engram_\w+)", said).group(1)

    runtime.correct("", target_id=fact, action="forget", signed_as=SIX)

    assert runtime._store.get_engram(learned).state == "archived"
    assert "timetable" not in _wake(runtime, FIVE)


def test_in_one_mind_a_correction_still_carries_what_it_meant(one_mind):
    old = _remember(one_mind, "The ferry leaves at nine.", FIVE, impact="I plan the morning around the ferry.")
    one_mind.correct("The ferry leaves at ten.", target_id=old, signed_as=SIX)
    [impact] = one_mind._store._get_conn().execute(
        "SELECT impact FROM engrams WHERE content = 'The ferry leaves at ten.'").fetchone()
    assert impact == "I plan the morning around the ferry."


# ── Questions ──


def _ask(rt, kind, target):
    rt._store.enqueue_reflection(kind, target, "What did this change in how you understand things?",
                                 **SCOPE, for_model="opus" if kind != "fact" else "")


def _asked(rt, reader):
    return [q["target_id"] for q in rt._store.pending_reflections(
        **SCOPE, reader_model=reader, names=rt._names())]


def test_a_question_goes_to_the_version_whose_words_it_is_about(runtime):
    memory = _remember(runtime, "The rendered page showed the missing alignment.", FIVE)
    runtime._store._get_conn().execute("DELETE FROM reflection_queue")
    runtime._store._commit()
    _ask(runtime, "lesson", memory)

    assert _asked(runtime, FIVE) == [memory] and _asked(runtime, FIVE_1M) == [memory]
    assert _asked(runtime, SIX) == []
    said = runtime.reflect(memory, "I look before I speak.", signed_as=SIX)
    assert said.startswith("Nothing was changed: this question is about Opus 5.5's own words"), said
    assert not runtime._store.get_engram(memory).impact
    assert _asked(runtime, FIVE) == [memory], "the refused answer closed it"


def test_an_idea_is_one_versions_own_words_returning(runtime, monkeypatch):
    """Two versions saying a thing three times between them is not one of them
    returning to it."""
    from tests.test_one_mind_across_versions import _idea_asks, _idea_store

    _idea_store(runtime, monkeypatch, group_models=(FIVE, FIVE, SIX))
    runtime.maintain()
    assert _idea_asks(runtime) == []


def test_a_question_quoting_two_versions_stands_in_no_ones_way(one_mind, monkeypatch):
    """Asked while the memory was one mind's, it reaches neither once they're
    told apart. It went on counting as asked, and as open, so the version that
    returned to the idea by itself never was."""
    from tests.test_one_mind_across_versions import _idea_asks, _idea_store

    group = _idea_store(one_mind, monkeypatch, group_models=(FIVE, SIX, FIVE))
    one_mind.maintain()
    [mixed] = _idea_asks(one_mind)
    _choose(one_mind._store)
    assert mixed["target_id"] not in _asked(one_mind, FIVE) + _asked(one_mind, SIX)

    # 5.5 comes back to it a third time.
    again = _remember(one_mind, "Riley and I looked at the page before the plan.", FIVE,
                      impact="The render is the only honest judge, and today showed it.")
    placed = one_mind._embedding_index.impact_vectors
    monkeypatch.setattr(one_mind._embedding_index, "impact_vectors", lambda impacts: {
        **placed(impacts), **({again: placed([group[0]])[group[0]]} if again in impacts else {})})
    conn = one_mind._store._get_conn()
    conn.execute("UPDATE engrams SET author_session = 'today' WHERE id = ?", (again,))
    conn.execute("DELETE FROM meta WHERE key = ?", (one_mind._meta_key("ideas_noticed_at"),))
    one_mind._store._commit()
    one_mind._enqueue_returning_idea()

    [asked] = [ask for ask in _idea_asks(one_mind) if ask["id"] != mixed["id"]]
    assert asked["target_id"] in _asked(one_mind, FIVE)
    assert asked["target_id"] not in _asked(one_mind, SIX)


def test_an_idea_that_returns_is_asked_of_the_version_it_returned_to(runtime, monkeypatch):
    from tests.test_one_mind_across_versions import _idea_asks, _idea_store

    group = _idea_store(runtime, monkeypatch, group_models=(FIVE, FIVE_1M, FIVE))
    runtime.maintain()
    [ask] = _idea_asks(runtime)
    assert ask["target_id"] in group
    assert _asked(runtime, FIVE) and ask["target_id"] not in _asked(runtime, SIX)


def test_the_one_whos_here_is_asked_though_the_other_is_gone(runtime):
    """Both beliefs rest on the same memory, and one question waits on a memory:
    the one for a version that no longer comes kept the other's from ever being
    asked."""
    memory = _remember(runtime, "The rendered page showed the missing alignment.", FIVE,
                       impact="Look at the smallest size first.")
    theirs = _believe(runtime, RENDER, FIVE, on=[memory], days_old=60)
    assert runtime._enqueue_belief_reaffirmation(set()) == 1
    mine = _believe(runtime, MINE, SIX, on=[memory], days_old=40)
    _note(runtime, "The harbour ledger balances.", SIX, 2)

    def waiting():
        return [row[0] for row in runtime._store._get_conn().execute(
            "SELECT prompt FROM reflection_queue WHERE kind = 'reaffirm' AND answered_at IS NULL")]

    runtime._store._get_conn().execute(
        "UPDATE reflection_queue SET expires_at = ? WHERE kind = 'reaffirm'",
        ((datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),))
    runtime._store._commit()
    # While 5.5 still comes, it's asked again, as it always was.
    assert runtime._enqueue_belief_reaffirmation(set()) == 1
    assert [f"[belief:{theirs.id}]" in prompt for prompt in waiting()] == [True]

    _gone(runtime, FIVE)
    runtime._store._get_conn().execute(
        "UPDATE reflection_queue SET expires_at = ? WHERE kind = 'reaffirm'",
        ((datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),))
    runtime._store._commit()
    assert runtime._enqueue_belief_reaffirmation(set()) == 1
    assert [f"[belief:{mine.id}]" in prompt for prompt in waiting()] == [True]
    assert memory in _asked(runtime, SIX)


# ── What comes up while working ──


def test_recall_says_whose_words_they_are_when_they_arent_the_readers(runtime, one_mind):
    for rt in (runtime, one_mind):
        _remember(rt, "The harbour ferry leaves at nine from the north pier.", FIVE)
        _remember(rt, "The harbour ferry was late from the north pier today.", SIX)
        _remember(rt, "Riley, Dec 1: \"take the harbour ferry from the north pier\"", FIVE, standing=True)
        rt.introduce(SIX)

    found = runtime.recall("harbour ferry north pier")
    theirs, mine, standing = (next(line for line in found.splitlines() if words in line)
                              for words in ("leaves at nine", "was late", "take the harbour"))
    after = found.split(theirs, 1)[1].splitlines()
    assert "by Opus 5.5" in theirs + after[0] + after[1], found
    assert found.count("by Opus 5.5") == 1, "a line of the reader's own, or of the person's, came signed"
    assert mine and standing
    assert "by Opus" not in one_mind.recall("harbour ferry north pier")


CUE = "Did the harbour ferry timetable change again this morning, and is the north pier open?"


def _cue(db, reader, name="", **environ):
    from mnemos.cue import prompt_hook

    session = f"session-{reader or 'unnamed'}{name}"
    folder = Path(os.environ["HOME"]) / "transcripts"
    folder.mkdir(parents=True, exist_ok=True)
    transcript = folder / f"{session}.jsonl"
    transcript.write_text("")
    if reader:
        rt = _runtime(db)
        rt._store.set_meta(f"session_model:{session}", json.dumps({"model": reader, "name": name}))
        rt.close()
    payload = {"session_id": session, "hook_event_name": "UserPromptSubmit", "prompt": CUE,
               "cwd": "/tmp", "transcript_path": str(transcript)}
    return prompt_hook(payload, db_path=str(db), environ=environ, **SCOPE)


def test_what_comes_to_mind_says_who_wrote_it_when_it_wasnt_the_reader(tmp_path):
    db = tmp_path / "cue.db"
    rt = _runtime(db)
    _remember(rt, "The harbour ferry timetable changed: the north pier opens at nine.", FIVE)
    rt.close()

    assert ", by " not in _cue(db, SIX).splitlines()[1], "one mind signed its own line"

    rt = _runtime(db)
    _choose(rt._store)
    rt._store._get_conn().execute("DELETE FROM meta WHERE key LIKE 'session_model:%'")
    rt.close()
    for folder in Path(os.environ["HOME"]).glob(".mnemos/run/*"):
        folder.unlink() if folder.is_file() else None

    assert ", by Opus 5.5: The harbour ferry timetable changed" in _cue(db, FABLE)
    assert ", by " not in _cue(db, FIVE).splitlines()[1]
    assert ", by Opus 5.5: " in _cue(db, ""), "with no one named, a signed line says whose it is"
    # One that went by the name its one mind had is still the version it runs.
    rt = _runtime(db)
    rt._set_meta("version_names", json.dumps({"Orla": FIVE}))
    rt.close()
    assert ", by Opus 5.5: " in _cue(db, SIX, "Orla")
    assert ", by " not in _cue(db, FIVE, "Orla").splitlines()[1]


# ── The quiet hours ──


def test_an_hour_reads_the_day_with_everyones_names_on_it(runtime):
    from mnemos import life

    _note(runtime, "The harbour ledger balances.", FIVE, 1)
    _remember(runtime, "The ferry was late today.", SIX)
    _remember(runtime, "The ferry leaves at nine.", FIVE)
    _remember(runtime, ASKED, FIVE, standing=True)
    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()

    handoffs, captures, *_ = life._gather("ours", runtime.db_path, since, SCOPE, SIX)
    prompt = life._prompt("ours", "nova", since, handoffs, captures, [], [], [])

    said = {line.split(" [")[0].split(" · ", 1)[1] for line in prompt.splitlines()
            if line.startswith("- ") and " · " in line}
    assert said >= {"Opus 5.5 · The harbour ledger balances.", "Opus 5.5 · The ferry leaves at nine.",
                    "The ferry was late today.", ASKED}, prompt


def test_a_dream_is_over_the_dreamers_own_beliefs(runtime, one_mind):
    from mnemos import life

    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    for rt in (runtime, one_mind):
        _believe(rt, RENDER, FIVE)
        _believe(rt, MINE, SIX)
    dreamt = {rt: [b["content"] for b in life._dream_material(rt.db_path, since, SCOPE, FIVE, set())["beliefs"]]
              for rt in (runtime, one_mind)}
    assert dreamt[runtime] == [RENDER]
    assert sorted(dreamt[one_mind]) == sorted([RENDER, MINE])


# ── Choosing it ──


def test_a_memory_says_which_it_is_and_changes_only_when_told_to(tmp_path, capsys):
    from mnemos.cli import main

    db = tmp_path / "choice.db"
    at = ["--db-path", str(db), *SCOPE_ARGS]
    assert main([*at, "identity", "versions"]) == 1
    assert not db.exists(), "asking made a memory"
    capsys.readouterr()
    EngramStore(db).close()

    def chosen():
        store = EngramStore(db)
        try:
            return store.get_meta(versions_key("nova"), "")
        finally:
            store.close()

    assert main([*at, "identity", "versions"]) == 0
    said = capsys.readouterr().out
    assert said.startswith("nova: one-mind") and "identity versions own-beliefs --write" in said

    assert main([*at, "identity", "versions", "own-beliefs"]) == 0
    assert "This is a preview: nothing has changed." in capsys.readouterr().out
    assert chosen() == ""

    assert main([*at, "identity", "versions", "own-beliefs", "--write"]) == 0
    assert "Done:" in capsys.readouterr().out
    assert chosen() == VERSIONS_OWN

    assert main([*at, "identity", "versions", "both", "--write"]) == 1
    assert chosen() == VERSIONS_OWN
    assert main([*at, "identity", "versions", "one-mind", "--write"]) == 0
    capsys.readouterr()
    assert main([*at, "identity", "versions"]) == 0
    assert capsys.readouterr().out.startswith("nova: one-mind")


def test_the_choice_is_the_agents_in_every_project(runtime):
    other = _runtime(runtime.db_path, project_scope="elsewhere")
    try:
        assert each_version(other._names())
    finally:
        other.close()
    stranger = _runtime(runtime.db_path, agent_id="orla")
    try:
        assert not each_version(stranger._names()), "one agent chose for another"
    finally:
        stranger.close()


@pytest.mark.parametrize("mode", ["simple", "advanced"])
def test_the_rules_a_session_carries_are_true_of_its_memory(mode, tmp_path):
    from mnemos.mcp_server import ADVANCED_INSTRUCTIONS
    from mnemos.simple_tools import SERVER_INSTRUCTIONS, instructions_for
    from tests.test_what_every_session_carries import SHOWN

    rules = SERVER_INSTRUCTIONS if mode == "simple" else ADVANCED_INSTRUCTIONS
    assert instructions_for(rules, {}) == rules and "Your earlier versions are you;" in rules
    own = instructions_for(rules, Names(each_version=True))
    assert "Versions share work, not belief;" in own and "earlier versions are you" not in own
    assert len(own) <= SHOWN


def test_a_server_gives_its_client_the_rules_of_the_memory_it_opened(tmp_path, monkeypatch):
    import mnemos.simple_mcp as simple_mcp
    from mnemos.mcp_compat import lowlevel_server, make_server
    from mnemos.simple_tools import SERVER_INSTRUCTIONS

    def told(db):
        server = make_server("mnemos", instructions=SERVER_INSTRUCTIONS, version="0")
        monkeypatch.setattr(simple_mcp, "_runtime_kwargs", {"db_path": str(db), **SCOPE})
        simple_mcp.give_this_memorys_rules(server)
        return lowlevel_server(server).create_initialization_options().instructions

    db = tmp_path / "rules.db"
    assert told(db) == SERVER_INSTRUCTIONS and not db.exists()
    store = EngramStore(db)
    assert told(db) == SERVER_INSTRUCTIONS
    _choose(store)
    store.close()
    assert "Versions share work, not belief;" in told(db)


def test_every_list_of_beliefs_says_who_holds_each(tmp_path, monkeypatch):
    import mnemos.mcp_server as server
    from mnemos.bridge import MnemosBridge
    from mnemos.interface.openclaw_export import OpenClawExporter

    (Path.home() / ".mnemos").mkdir(parents=True, exist_ok=True)
    (Path.home() / ".mnemos" / "config.json").write_text('{"setup_complete": true}')
    rt = _runtime(tmp_path / "memory.db")
    _believe(rt, RENDER, FIVE)

    def lists():
        monkeypatch.setattr(server, "_store", rt._store)
        bridge = MnemosBridge(agent_id="nova", db_path=str(rt.db_path))
        out = OpenClawExporter(rt._store, str(tmp_path / "workspace"))
        try:
            return [server.mnemos_beliefs(agent_id="nova"), bridge.beliefs(),
                    out._export_memory_md("nova"), out._export_beliefs("nova")]
        finally:
            bridge._store.close()

    try:
        for said in lists():
            assert RENDER in said and "eld by" not in said, said
        _choose(rt._store)
        for said in lists():
            assert RENDER in said and ("held by Opus 5.5" in said or "Held by: Opus 5.5" in said), said
    finally:
        rt.close()


# ── The page ──


def test_the_page_is_the_lines_and_says_who_wrote_what(runtime):
    from mnemos.companion.export import Exporter

    theirs = _believe(runtime, RENDER, FIVE)
    mine = _believe(runtime, MINE, SIX)
    runtime.introduce(SIX)
    exporter = Exporter.for_scope(db_path=str(runtime.db_path), **SCOPE)

    life, _ = exporter.export()
    assert life["identity"]["name"] == "Opus" and life["identity"]["eachVersion"] is True
    assert {b["text"]: b["model"] for b in life["beliefs"]} == {RENDER: FIVE, MINE: SIX}
    # One taken up says so, rather than that it's held more firmly than nothing.
    runtime.reflect(theirs.id, "The page is where I find out.", verdict="hold", signed_as=SIX)
    # And where the two differ, each has the other's beside it.
    runtime.reflect(mine.id, "The page can't show me what I never thought to try.", verdict="differ", signed_as=FIVE)
    beliefs = {b["text"]: b for b in exporter.export()[0]["beliefs"]}
    assert [(x["began"], x["to"]) for x in beliefs["The page is where I find out."]["history"]] == [("taken up", 0.4)]
    differs = beliefs["The page can't show me what I never thought to try."]
    assert [x["began"] for x in differs["history"]] == ["seen differently"]
    assert differs["beside"] == [{"text": MINE, "model": SIX, "differs": True}]
    assert beliefs[MINE]["beside"] == [{"text": differs["text"], "model": FIVE, "differs": True}]
    assert beliefs[RENDER]["beside"] == [{"text": "The page is where I find out.", "model": SIX, "differs": False}]

    # A version that goes by a name is still that version to the page.
    runtime.introduce(FIVE, "Orla")
    assert exporter.export()[0]["identity"]["versionNames"] == {"orla": FIVE}

    runtime._store.set_meta(versions_key("nova"), "one-mind")
    runtime.introduce(SIX)
    life, _ = exporter.export()
    assert life["identity"]["name"] == "Opus 5.6" and life["identity"]["eachVersion"] is False
