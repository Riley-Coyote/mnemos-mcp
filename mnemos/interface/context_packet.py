"""The session-start packet: one builder for the hook and ``mnemos_context``.

The packet is where this memory does its work. An agent reads it at the start
of every session; recall is called far less often. It holds what matters and
nothing else, in the order the reader needs it, and a section with nothing to
say is left out rather than announced empty.

It is written as the reader waking, not as a briefing about someone. A mind
that reads "Yours (Opus 5.5), if you are Opus 5.5" and a list of ids reads
about the one who wrote its notes; it doesn't remember being them (as one
agent put it on first connecting, its continuity "arrived as a briefing"). So
the reader speaks as "I", what is its own carries no signature, what a
colleague left carries theirs, and the machinery (ids, confidences, calls) sits
apart at the end, for the tools:

0. The opening: when and where, and who the reader is with; the first wake
   that crosses a restart ends it with the first thing kept here ("I still
   have what I kept before: ..."), once (``first_restart``).
1. What I've come to see: each belief once, the firm ones apart from the ones
   still forming.
2. Where I was: one handoff whole, the reader's own, else the newest one left
   where the reader works (``mnemos.place``), else the newest; then a short
   line for every other note a session left in the last three days, this
   place's first, each with its age and, when it isn't the reader's, its
   model. Then, when the latest journal entry is under three days old, its
   first line ("last time I wrote in my journal (5 hours ago): ...").
3. What's been changing in me: the reader's newest impact lines, up to five.
4. What I keep coming back to: the ideas the noticer found in the agent's own
   words, up to two, until one becomes a belief.
5. The person (or "who i'm with"): what the agent marked standing, how the
   person wants it to work in every session: the newest mark first, up to
   five, one line each in the memory's own words, and a count of the rest.
6. A question: at most one thing the agent's memory is waiting on it for.
7. While I was away: the reader's own quiet hour, when one ended since the
   last packet, what the person wrote into this memory with ``mnemos
   remember`` or ``mnemos correct`` since the last wake that showed it, at
   most three, oldest first, one line saying the person let memories go
   (``mnemos forget``) and on which days, never their words, and the
   person's replies to the agent's notes, and notes of their own, that
   haven't reached a packet yet, at most three, each delivered once.
8. For the memory tools: the ids and calls for what the packet showed, in the
   order it showed them, never to be shown to the person.

Event notes, foundational notes and upkeep's report are not in it; recall
finds them.

The voice follows who is reading. The reader is this memory's resident when
its model line wrote most of the signed notes here (``resident_model``), and
then the store-wide things (beliefs, unsigned notes) are its own; an earlier
version of its line is itself. A mind its person named signs with its name,
which is the line that gave it (``authorship.declared_names``), and a reader
whose session introduced itself with the name is the mind too. Another kind of model is a guest: its own notes
are still its own, the rest is labelled with who wrote
it, and the opening says whose memory it is visiting. A reader the harness
didn't name is told once, in the opening, that it is visiting unless it is
the resident; its notes and journal are then placed as the resident's, so the
resident's own read as its own and another kind of model's as a colleague's,
and the resident's latest quiet hour shows. The rest stays labelled with who
wrote it.

A memory can choose to be a lineage instead (``mnemos identity versions
own-beliefs``): the record is every version's of the reader's line, and each
version forms its own beliefs. Then "I" and "me" are the reader's own version's
alone. What another version left carries its name and is still the reader's to
go on from ("where we were"); its beliefs show as its own, each with where it
came from, until the reader takes one up; one the two see differently shows to
both, side by side; its lessons are "what we've been learning"; and a question
about its words waits for it. What the person asked
for stays as it is for every version, with no name on it. A reader of the
version that wrote it all wakes to the same notes, lessons and beliefs it would
have without the choice.

The SessionStart hook injects this text and ``mnemos_context`` returns it, so the
two can no longer disagree. Building it never runs maintenance. Besides the
handoff shown whole, it stays under ``PACKET_MAX_CHARS``: that handoff is never
cut and takes no room from the rest, notes are cut at a sentence boundary, and
``mnemos_recall(<id>)`` returns a note whole.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Iterable, Mapping
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from .. import code_version
from ..authorship import (
    Names,
    called,
    clean_model_id,
    clean_session_id,
    display_name,
    each_version,
    from_same_session,
    introduced_as,
    introductions,
    is_no_ones,
    line_name,
    memory_names,
    model_line,
    model_version,
    names_every_version,
    reads_as_a_model,
    same_mind,
    same_self,
    says_no_version,
    session_introduction_key,
    version_names,
    version_names_key,
)
from ..core.belief import side_by_side
from ..dream_journal import DREAM_JOURNAL_TAG
from ..retrieval.reactive import ReactiveRetriever, RetrievalResult
from ..attribution import origin_suffix
from ..place import place_name, place_of, place_words
from ..simple_scope import named_in_the_environment

if TYPE_CHECKING:
    from ..store.sqlite_store import EngramStore


_CHARS_PER_TOKEN = 4

# A briefing longer than this is no longer read closely. The handoff shown
# whole is never cut and is not counted here: a long one used to push out
# everything else (on a real store, Oct 12 2026, a 4,800-character handoff
# left no beliefs, nothing that had been changing and no question). With 6,000
# here, the short lines for the other live threads were the first thing cut,
# and a session woke with one thread of the eight in progress.
PACKET_MAX_CHARS = 8000
DEFAULT_TOKEN_BUDGET = PACKET_MAX_CHARS // _CHARS_PER_TOKEN

# At most this many questions per packet. A packet that asks for work every
# time becomes a chore list appended to every conversation.
PACKET_QUESTIONS = 1

_BELIEFS_SHOWN = 6

# What the agent marked standing: how the human wants it to work in every
# session, not just now. A standing rule is obeyed, not recalled, so no usage
# signal (reinforcement, recency, recall) can be trusted to bring it here; the
# agent's own mark does. The newest marks open the section on who the agent is
# with, this many, one line each; the closing section says how to list the rest.
STANDING_SHOWN = 5
# How long a standing line may run, cut at a sentence boundary. Each is a rule
# to follow in this session, so it is not shortened to make room: when the
# packet must lose something, these are the last lines to go.
STANDING_CHARS = 320
STANDING_LABEL = "Standing, how the human wants you to work in every session:"
STANDING_LIST_CALL = 'mnemos_recall(query="", standing=true)'
# A capture keeps its context after its words, after a blank line. A standing
# line is the words themselves.
_CONTEXT_MARK = "\n\nContext: "

# How long a note may run before it is cut, tried in turn until the packet fits.
# A typical note on a real store is about a thousand characters.
_NOTE_CHARS = (420, 320, 240, 160, 100)
# Other sessions' handoffs are one short line each: enough to tell which thread
# it is and who left it (handoffs open with a headline). Shown whole, they
# would fill the packet (a typical one is about 2,000 characters), and up to
# seven of them are listed.
_OTHER_HANDOFF_CHARS = 200
# A light wake (``wake="light"``) cuts the reader's handoff here: a quick
# session needs where things stand, and the id reads the rest whole.
LIGHT_HANDOFF_CHARS = 700

_HEADER = "## waking up"
# For the tools that list handoffs on request (``simple_runtime``), which speak
# to the agent rather than as it.
COLLEAGUE_LINE = (
    "A colleague's note is theirs: take what's useful and don't claim its work as yours."
)
# The same, in the packet, where the reader speaks.
_COLLEAGUE_OWN_WORDS = (
    "A colleague's note is theirs: I take what's useful and don't claim the work."
)

# Whose note is it, as the reader should take it. Kin is another version of the
# reader's line, in a memory where each holds its own beliefs (``Names``): not
# the reader's words, and still the reader's work.
_OWN = "own"
KIN = "kin"
_COLLEAGUE = "colleague"
_UNPLACED = "unplaced"

# Who is reading, relative to this memory: its resident, a guest (another
# model), or a reader the harness didn't name.
SELF = "self"
GUEST = "guest"
UNKNOWN = "unknown"

# A belief below this confidence is shown as still forming.
_FIRM = 0.5

# The latest journal entry is shown, as its first line, only while it is this
# recent; past it, it is the journal's to keep, found by recall. The agent's
# own words are not shown stale as though they were news.
JOURNAL_LIVE = timedelta(days=3)
_JOURNAL_LINE_CHARS = 240
# How many entries back the reader's own latest is looked for, when another
# version wrote the newest (``_my_latest_journal``).
_JOURNAL_LOOKED_AT = 50
# When the reader's own beliefs leave no room for another version's, this many
# of those it came to last still show (``_line_beliefs``): two versions that
# grew apart without either waking to it would be worse off than two memories.
_LINE_NEWEST = 2
# The most replies kept for one version that hasn't woken to them yet
# (``_keep_for_their_writers``).
_REPLIES_KEPT = 20
# The person's replies a packet hands over at most, oldest first; the rest wait
# for the next waking. A reply is never left out for room (a reply left out
# would be marked delivered unread), so each is cut at a sentence boundary
# instead, and the whole waits behind its id.
REPLIES_SHOWN = 3
_REPLY_CHARS = 700
_REPLIED_NOTE_CHARS = 100
# My notes the person hasn't read yet: said once, as how many, with the newest's
# first line; at most this many are read to count them.
WAITING_NOTES_READ = 200
_WAITING_NOTE_CHARS = 160

# What has been changing in the reader: its newest impact lines, this many.
CHANGING_SHOWN = 5
# The ideas the noticer found that the reader keeps coming back to, this many.
RETURNING_SHOWN = 2
# A quiet hour shows once, when it ended after the last delivery; with none
# recorded, while it is this recent.
HOUR_LIVE = timedelta(days=3)
# Where each version holds its own beliefs, whose memory this mostly is goes by
# who has written most of it this lately (``resident_model``): a new version's
# first note doesn't make it theirs.
RESIDENT_LATELY = timedelta(days=7)
_WAKE_LINE_CHARS = 160
# What another version believes, or makes of a belief beside it: whole, for any
# belief said as one is, and never so long that it takes the room of what is the
# reader's own.
_THEIRS_CHARS = 600
# What the person wrote into this memory (``mnemos remember``), this many at
# most, oldest first: each shows once, those written after the last wake that
# showed one (meta ``person_words_shown_at``); with none shown yet, those of
# the last ``PERSON_WORDS_LIVE``.
PERSON_WORDS_SHOWN = 3
PERSON_WORDS_LIVE = timedelta(days=3)
_PERSON_WORDS_CHARS = 200
# The first capture's words, as the first wake across a restart says them.
_FIRST_RESTART_CHARS = 120


def build_context_packet(
    store: "EngramStore",
    query: str = "",
    *,
    agent_id: str = "default",
    person_id: str = "user",
    project_scope: str = "global",
    session_id: str = "",
    token_budget: int = DEFAULT_TOKEN_BUDGET,
    include_prompt: bool = True,
    include_engrams: bool = True,
    include_reflections: bool = True,
    mark_surfaced: bool = True,
    max_functional: int = 10,
    max_hypomnema: int = 8,
    max_engrams: int = 6,
    reader_model: str = "",
    reader_session: str = "",
    reader_project_id: str = "",
    workdir: str = "",
    older_than_store: bool | None = None,
    person_name: str = "",
    now: datetime | None = None,
    wake: str = "full",
    session_counter: int | None = None,
    footer: str = "",
) -> dict[str, Any]:
    """Build the packet an agent reads before its first turn.

    ``footer`` is one last line about this process rather than the memory
    (``words_only_wake_line``): it ends a packet that has a body, and its room
    is taken from the budget, so the packet with it stays as long as without.

    ``reader_model`` and ``reader_session`` are the model and harness session
    about to read it, when the harness says: they decide whether a handoff is
    the reader's own or a colleague's, and whether the reader wakes as this
    memory's resident. ``workdir`` is the folder the session works in. Its
    name and its repository's name say where it wakes; they never choose
    whose memory this is.

    ``person_name`` is the name of the person this memory works with, when the
    operator gave one; without it the packet says "who i'm with". ``now`` is
    the moment of waking (local time), for tests; it defaults to the clock.

    ``session_counter`` is the runtime's session count, when the caller has
    one: with ``reader_session`` it tells whether this wake is a later
    session than the first capture (``first_restart``).

    ``older_than_store`` says whether this code is older than the store (the
    runtime passes its own check). Code older than the store shows no question
    and spends no showing. Left as None, the store's minimum decides.

    ``query`` is used only with ``include_engrams``: long-term graph recall for
    that cue, appended after the briefing. ``session_id``, ``max_functional``
    and ``max_hypomnema`` are accepted for existing callers; the briefing has no
    functional-memory section and fixed section sizes.
    """
    del session_id, max_functional, max_hypomnema  # accepted, not used
    wake = wake.lower() if isinstance(wake, str) else wake
    wake = wake if wake in ("full", "light") else "full"
    scope = {"agent_id": agent_id, "person_id": person_id, "project_scope": project_scope}
    reader_model = clean_model_id(reader_model)
    reader_session = clean_session_id(reader_session)
    if older_than_store is None:
        older_than_store = _older_than(store)

    handoffs = store.live_handoffs(
        **scope, reader_session=reader_session, reader_place=place_of(workdir),
        reader_project_id=reader_project_id,
    )
    handoff = handoffs[0] if handoffs else None

    # Every standing memory in scope, the newest mark first, each said once, as
    # its standing line.
    standing = _standing(store, scope)
    standing_ids = {item["id"] for item in standing}
    notes = [
        entry for entry in store.search_hypomnema(
            "", **scope, limit=_MAX_NOTES, exclude_kinds=("handoff", "maintenance_report"),
        )
        if DREAM_JOURNAL_TAG not in (entry.get("tags") or [])
    ]
    standing_notes: dict[str, list[str]] = {}
    for entry in notes:
        if entry.get("graduated_to_engram_id") in standing_ids:
            standing_notes.setdefault(entry["graduated_to_engram_id"], []).append(entry["id"])
    place = place_words(workdir)

    # A mind its person named signs with its name. The name is the line that
    # gave it (``declared_names``), so the hook's reader, the harness's model
    # id, wakes as the mind; and so does a reader whose session introduced
    # itself with the name.
    names, given = _declared(store, scope)
    reader_model = _introduced_reader(store, reader_model, reader_session, names, given)
    resident = resident_model(store, scope)
    owner = reader_model or resident
    woke = now or datetime.now().astimezone()
    if woke.tzinfo is None:
        woke = woke.astimezone()
    held = store.get_beliefs(agent_id, active_only=True)
    own = _beliefs_for(held, reader_model, resident, names)
    beside = beliefs_beside(store, held, own, names)
    beliefs = [
        {**_serialize_belief(b), **({"beside": beside[b.id]} if b.id in beside else {})}
        for b in _beliefs_shown(own, beside)
    ]
    theirs = _line_beliefs(held, owner, resident, names, beside, room=_BELIEFS_SHOWN - len(beliefs))
    came_from = {} if wake == "light" else _where_they_came_from(store, scope, theirs, woke, names)
    line_beliefs = [
        {**_serialize_belief(b), "by": called(b.author_model, names),
         "version": model_version(b.author_model, names), "from": came_from.get(b.id, ""),
         "no_ones": is_no_ones(b.author_model, names, lambda: (owner, *(one.author_model for one in held)))}
        for b in theirs
    ]

    questions: list[dict[str, Any]] = []
    if wake != "light" and include_reflections and not older_than_store:
        try:
            questions = store.pending_reflections(
                **scope, limit=PACKET_QUESTIONS, reader_model=reader_model or resident,
                names=names,
            )
        except Exception:
            # A packet must never fail because of the reflection queue.
            questions = []

    voice = reader_voice(reader_model, resident, names)
    changing = [] if wake == "light" else _changing(store, scope, owner, names)
    returning = (
        [] if wake == "light" or voice != SELF
        else _returning(store, scope, agent_id, owner, names)
    )

    found: list[RetrievalResult] = []
    if wake != "light" and include_engrams and query.strip():
        found = _graph_recall(store, query, scope, max_engrams)

    journal = None if wake == "light" else _latest_journal(store, scope, woke)
    my_journal = _my_latest_journal(store, scope, woke, journal, reader_model, names)
    # Showing a reply marks it delivered. Leave it for the conversation,
    # even when one of my own hours starts with a full wake.
    in_hour = bool(named_in_the_environment("MNEMOS_HOUR_ID").strip())
    replies = [] if wake == "light" or in_hour else _waiting_replies(store, scope, reader_model, names)
    # Waiting notes are also kept from guests: the notes aren't theirs.
    waiting_notes = (
        [] if wake == "light" or voice not in (SELF, UNKNOWN) or in_hour
        else _waiting_notes(store, scope)
    )
    person_words = [] if wake == "light" else _person_words(store, scope, woke)
    person_letgo = [] if wake == "light" else _person_letgo(store, scope)
    kept_before = (
        None if wake == "light"
        else first_restart(store, scope, reader_session, session_counter)
    )
    # Read before this packet records its delivery: an hour shows once. A
    # reader no one named gets the resident's, as it gets its notes
    # (``_placing_reader``).
    hour = (
        None if wake == "light" or voice not in (SELF, UNKNOWN)
        else _latest_hour(store, scope, owner, woke, names, reader=reader_model)
    )

    packet: dict[str, Any] = {
        "include_engrams": include_engrams,
        "reader_model": reader_model,
        "reader_session": reader_session,
        "resident": resident,
        "voice": voice,
        # The mind's given name and the line that gave it, so every signature
        # is placed by the same rule (``same_mind``); the name, as given, for
        # the opening and headings that say whose memory this is.
        "names": names,
        "given_name": given if given and same_self(given, resident, names) else "",
        "person_name": " ".join((person_name or "").split())[:80],
        "woke_at": woke.isoformat(),
        "wake": wake,
        "place": place_name(workdir),
        "workdir": workdir,
        "place_words": sorted(place),
        "older_than_store": older_than_store,
        "scope": dict(scope),
        "query": query,
        "handoff": handoff,
        "other_handoffs": [] if wake == "light" else handoffs[1:],
        "standing": standing,
        "standing_notes": standing_notes,
        # The waking note is the agent's own words. Event notes, foundational
        # notes and upkeep's report are not in it; recall finds them. Their
        # keys stay, empty, for callers that read them.
        "hypomnema": [],
        "beliefs": beliefs,
        "line_beliefs": line_beliefs,
        "reflections": questions,
        "maintenance_report": None,
        "maintenance_reports": [],
        "journal": journal,
        "my_journal": my_journal,
        "replies": replies,
        "waiting_notes": waiting_notes,
        "person_words": person_words,
        "person_letgo": person_letgo,
        "first_restart": kept_before,
        "changing": changing,
        "returning": returning,
        "hour": hour,
        "mnemos_engrams": [_serialize_retrieval_result(result, store) for result in found],
    }

    packet["footer"] = footer
    max_chars = _max_chars(token_budget) + handoff_room(packet) - _footer_room(packet)
    text, shown = _render(packet, max_chars=max_chars)
    packet["shown"] = shown
    # The opening, and the first restart's line in it, show only with a body.
    said_kept_before = bool(kept_before and text)
    # What the briefing rendered is what it showed: the ids a later section
    # must not repeat, and nothing it selected but cut for room.
    text, kept = _append_graph(packet, text, max_chars)
    text = _with_footer(packet, text)
    packet["mnemos_engrams"] = kept
    if mark_surfaced and wake != "light":
        _record_delivery(
            store, scope, shown, deliver_replies=not older_than_store,
            person_words=person_words, person_letgo=person_letgo,
            waiting_notes=waiting_notes, first_restart_shown=said_kept_before,
            hour_shown_key=_hour_shown_key(scope, reader_model, names),
        )
        if not older_than_store and shown["replies"]:
            _keep_for_their_writers(store, scope, replies, shown["replies"], reader_model, names)
    if kept:
        # Recall for a cue is a use, and only what the reader was shown is
        # reinforced: once per session, never by code older than the store
        # (see ReactiveRetriever.reinforce). The briefing's own sections
        # reinforce nothing.
        shown_ids_kept = {entry["id"] for entry in kept}
        ReactiveRetriever(store).reinforce(
            [result for result in found if result.engram.id in shown_ids_kept],
            query,
            agent_id=agent_id,
            session=reader_session or None,
        )
    if include_prompt:
        packet["prompt"] = text
    return packet


def format_context_packet(
    packet: dict[str, Any], *, token_budget: int = DEFAULT_TOKEN_BUDGET,
) -> str:
    """The briefing text for a packet ``build_context_packet`` returned."""
    max_chars = _max_chars(token_budget) + handoff_room(packet) - _footer_room(packet)
    text, shown = _render(packet, max_chars=max_chars)
    return _with_footer(packet, _append_graph({**packet, "shown": shown}, text, max_chars)[0])


def _footer_room(packet: dict[str, Any]) -> int:
    footer = packet.get("footer") or ""
    return len(footer) + 2 if footer else 0


def _with_footer(packet: dict[str, Any], text: str) -> str:
    """``text`` with the packet's footer after it, when it has a body."""
    footer = packet.get("footer") or ""
    return f"{text}\n\n{footer}" if footer and text else text


def carried_count(packet: dict[str, Any]) -> int:
    """How many handoffs, standing memories, notes, reports, journal lines,
    replies, the person's own words, lines about what the person let go,
    changing lines, returning ideas, beliefs, quiet hours and questions the
    packet showed after its budget: 0 means the session started from nothing.
    A question counts: it asks about a memory of this scope, so a wake that
    shows only one is memory read, not amnesia."""
    shown = packet.get("shown") or {}
    return (
        len(shown.get("questions") or [])
        + len(shown.get("handoffs") or [])
        + len(shown.get("standing") or [])
        + len(shown.get("notes") or [])
        + int(bool(shown.get("report")))
        + int(bool(shown.get("journal")))
        + len(shown.get("replies") or [])
        + len(shown.get("person_words") or [])
        + int(bool(shown.get("person_letgo")))
        + len(shown.get("changing") or [])
        + len(shown.get("returning") or [])
        + len(shown.get("beliefs") or [])
        + int(bool(shown.get("hour")))
    )


def shown_ids(packet: dict[str, Any]) -> set[str]:
    """The ids of everything the packet rendered: handoffs, standing memories
    and the notes paired with them, notes, lessons (an engram's id), the
    report, the journal entry and the replies. Only what survived the budget
    counts; a note selected but cut for room was not shown. A caller appending
    more to the packet leaves these out, so nothing is shown twice."""
    shown = packet.get("shown") or {}
    ids = set(shown.get("handoffs") or []) | set(shown.get("notes") or [])
    ids.update(shown.get("replies") or [])
    if shown.get("journal"):
        ids.add(shown["journal"])
    paired = packet.get("standing_notes") or {}
    for engram_id in shown.get("standing") or []:
        ids.add(engram_id)
        ids.update(paired.get(engram_id) or [])
    if shown.get("report"):
        ids.add(shown["report"])
    return ids


def shown_memories(packet: dict[str, Any]) -> tuple[set[str], list[str]]:
    """What the briefing showed, as the cue must know it to never show it again
    in the session: every id ``shown_ids`` names, with the memory each shown
    note is one object with (a capture's note and memory, R07), the memory
    each question shown asks about, each memory whose impact line shows as
    changing, each memory of an idea shown as returning, each memory of the
    person's words shown, and every memory its graph section showed
    (``--include-graph``); and the whole words of each standing memory, impact
    line, person's words and graph memory shown, since the same words can sit
    under another id."""
    ids = shown_ids(packet)
    shown = packet.get("shown") or {}
    rendered = set(shown.get("notes") or []) | set(shown.get("standing") or [])
    texts: list[str] = []
    for entry in packet.get("standing") or []:
        if entry.get("id") not in rendered:
            continue
        paired = entry.get("graduated_to_engram_id")
        if paired:
            ids.add(paired)
        words = entry.get("content") or entry.get("text") or ""
        if words:
            texts.append(words.split(_CONTEXT_MARK, 1)[0])
    # What the new note shows of memories (Ready C): the memory each question
    # shown asks about, whose words it quotes; the memories whose impact lines
    # show as what has been changing in me; and each idea shown as returning.
    asked = set(shown.get("questions") or [])
    for item in packet.get("reflections") or []:
        if item.get("id") in asked and item.get("target_id"):
            ids.add(item["target_id"])
    changing = set(shown.get("changing") or [])
    ids.update(changing)
    for item in packet.get("changing") or []:
        if item.get("id") in changing:
            texts.extend(item[words] for words in ("text", "now") if item.get(words))
    for joined in shown.get("returning") or []:
        ids.update(engram_id for engram_id in joined.split(",") if engram_id)
    # What the person wrote into my memory, as its line showed it.
    told = set(shown.get("person_words") or [])
    ids.update(told)
    for item in packet.get("person_words") or []:
        if item.get("id") in told:
            words = _person_words_line(item)
            if words:
                texts.append(words)
    # What the graph section kept: ``build_context_packet`` leaves only those.
    for entry in packet.get("mnemos_engrams") or []:
        ids.add(entry["id"])
        for words in (entry.get("impact"), entry.get("content")):
            if words:
                texts.append(words.split(_CONTEXT_MARK, 1)[0])
    return ids, texts


def fit_section(
    heading: str, groups: list[tuple[str, list[tuple[Any, str]]]], room: int,
) -> tuple[str, list[Any]]:
    """A section of whole entries that fits in ``room`` characters.

    ``groups`` are ``(label, [(key, entry text), ...])`` in rank order; a label
    is printed only above an entry kept under it ("" prints none). An entry
    that doesn't fit is dropped whole, never cut, and later ones may still
    fit. Returns the text and the keys of the entries kept, or ``("", [])``
    when none fits.
    """
    lines = [heading]
    used = len(heading)
    kept: list[Any] = []
    for label, entries in groups:
        labelled = not label
        for key, text in entries:
            cost = len(text) + 1 + (0 if labelled else len(label) + 1)
            if used + cost > room:
                continue
            if not labelled:
                lines.append(label)
                labelled = True
            lines.append(text)
            used += cost
            kept.append(key)
    return ("\n".join(lines), kept) if kept else ("", [])


def room_after(text: str, max_chars: int) -> int:
    """How long a section appended after ``text`` may be, separator included,
    for the whole to stay under ``max_chars``."""
    return max_chars - 1 - len(text) - (2 if text else 0)


# ── When recall matches words only ──

# How meaning search turns on, for each reason it's off (``meaning_off``).
TURN_MEANING_ON = {
    "not installed": 'pip install "mnemos-continuity[embeddings]", then mnemos embeddings download',
    "not downloaded": "mnemos embeddings download",
}


# Someone who keeps recall to words on purpose can turn the wake's line and an
# empty recall's off: MNEMOS_WORDS_ONLY_NOTICE=off. `mnemos doctor`, the health
# card and `mnemos connect` still say it.
WORDS_ONLY_NOTICE = "MNEMOS_WORDS_ONLY_NOTICE"


def _notice_turned_off() -> bool:
    try:
        from ..simple_scope import named_in_the_environment

        said = named_in_the_environment(WORDS_ONLY_NOTICE)
    except Exception:
        return False
    return said.strip().lower() in ("off", "0", "no", "false")


def words_only_wake_line(reason: str) -> str:
    """The wake's one line while recall matches words only (``reason``, from
    ``embedding_index.meaning_off``), or ``""`` while it matches meaning too.

    It shows in every wake while meaning search is off, and in none once it's
    on: each session is a mind that wasn't told, and what it does with an
    empty recall depends on knowing that a memory put in other words was never
    looked for. One line, so it never crowds the memory out. Without it, a
    store of a thousand memories and a search for "a password hidden in
    kitchenware" that missed "the copper kettle holds ..." read as nothing
    there (a user's agent, Nov 2026). ``WORDS_ONLY_NOTICE`` turns it off."""
    if not reason or _notice_turned_off():
        return ""
    how = TURN_MEANING_ON.get(reason)
    fix = f"meaning search turns on with: {how}." if how else "mnemos doctor says why meaning search is off."
    return f"My recall matches words only here, not meaning, so a memory put in other words won't come back; {fix}"


def words_only_empty_line(reason: str) -> str:
    """What an empty recall adds while recall matches words only, or ``""``
    (and ``""`` with ``WORDS_ONLY_NOTICE`` off)."""
    if not reason or _notice_turned_off():
        return ""
    how = TURN_MEANING_ON.get(reason)
    fix = f"To turn it on: {how}." if how else "mnemos_health says why."
    return (
        "Meaning search is off here, so only words were searched: a memory put "
        f"in other words can still be there. {fix}"
    )


# ── Whose note is it ──


def whose_handoff(
    note: dict[str, Any], reader_model: str = "", reader_session: str = "",
    names: dict[str, str] | None = None,
) -> tuple[str, str]:
    """How a handoff is introduced to its reader, and whose it is.

    Returns the label ("Yours (Opus 5.5), from another session, 5 hours ago")
    and one of ``own``, ``kin``, ``colleague`` or ``unplaced``.

    A note the reader's own model line left is the reader's, from this session
    or another one, and from any version of the line: several sessions of one
    model often work in parallel, and each is the same agent (Riley's
    decision, 2026-09-26). A note another kind of model left is a colleague's,
    even in this session, where it means the model was switched. When the reader's model isn't known, or the note isn't
    signed, the label says so and the reader is left to judge. Where each version
    holds its own beliefs, a note another version left is kin: "Opus 5.5's",
    neither the reader's words nor a colleague's.

    This is the wording of the tools that list handoffs on request; the packet
    introduces the same decision in the reader's own voice (``when_left``).
    ``names`` is the store's given name (``declared_names``).
    """
    whose, name, age, session = _whose(note, reader_model, reader_session, names)
    where = {True: "from this session", False: "from another session"}.get(session)
    if whose == _COLLEAGUE:
        during = ", earlier in this session" if session is True else ""
        return f"From {name}, a colleague{during}, {age}" + origin_suffix(note), _COLLEAGUE
    if whose == KIN:
        return _joined(f"{name}'s", where, age) + origin_suffix(note), KIN
    if whose == _OWN:
        if name:
            return _joined(f"Yours ({name})", where, age) + origin_suffix(note), _OWN
        return f"Yours, from this session, {age} (unsigned)" + origin_suffix(note), _OWN
    elsewhere = " in another session" if session is False else ""
    if name:
        return f"From {name}{elsewhere}, {age} (yours if you are {name})" + origin_suffix(note), _UNPLACED
    return f"Unsigned{elsewhere}, {age} (maybe yours, maybe a colleague's)" + origin_suffix(note), _UNPLACED


def when_left(
    note: dict[str, Any], reader_model: str = "", reader_session: str = "",
    names: dict[str, str] | None = None,
) -> tuple[str, str]:
    """How the packet introduces a handoff, and whose it is.

    The reader's own note says only when and where it was left ("2 hours ago,
    this session"): a note of one's own isn't signed to oneself. A colleague's
    says who ("Fable 5, a colleague, 26 hours ago"), and another version's of the
    reader's own line, where versions are told apart, only says which one ("Opus
    5.5, 9 hours ago"). A note the reader can't
    place says whose signature it carries, with no "if you are" in it: the
    opening line of the packet says once what a reader who isn't this
    memory's resident should make of it.
    """
    whose, name, age, session = _whose(note, reader_model, reader_session, names)
    if whose in (_OWN, KIN):
        where = {True: "this session", False: "in another session"}.get(session)
        return _joined(name if whose == KIN else None, age, where) + origin_suffix(note), whose
    if whose == _COLLEAGUE:
        during = "earlier in this session" if session is True else None
        return _joined(f"{name}, a colleague", during, age) + origin_suffix(note), _COLLEAGUE
    elsewhere = "in another session" if session is False else None
    return _joined(name or "unsigned", age, elsewhere) + origin_suffix(note), _UNPLACED


def _whose(
    note: dict[str, Any], reader_model: str, reader_session: str,
    names: dict[str, str] | None = None,
) -> tuple[str, str, str, bool | None]:
    """Whose a handoff is (``own``, ``kin``, ``colleague`` or ``unplaced``), with
    its author's name, its age, and whether the reader's session left it."""
    author = clean_model_id(note.get("author_model") or "")
    reader = clean_model_id(reader_model)
    session = from_same_session(reader_session, note.get("author_session"))
    age = _age_text(note.get("created_at"))
    name = called(author, names)
    if author and reader and not same_mind(author, reader, names):
        return _COLLEAGUE, name, age, session
    if author and reader and not same_self(author, reader, names):
        return KIN, name, age, session
    if (author and (reader or session is True)) or (not author and session is True):
        return _OWN, name, age, session
    return _UNPLACED, name, age, session


def _placing_reader(packet: dict[str, Any]) -> str:
    """Whom the packet places a signed note against: the reader, or, when the
    harness didn't name one, this memory's resident. The opening has already
    told a reader that isn't the resident that it is visiting
    (``_opening_line``), so the resident's own note reads as its own, not as a
    colleague's (Riley, 2026-10-27), and only another kind of model's note is
    a colleague's. Where each version holds its own beliefs, a reader no one
    named could be any of them, so it is placed as the line: every version's
    note then carries its name, and the reader knows its own."""
    return packet.get("reader_model") or _any_of(packet.get("resident") or "", packet.get("names"))


def _any_of(resident: str, names: dict[str, str] | None) -> str:
    """Whom a reader no one named is placed as: this memory's resident, or,
    where versions are told apart, its line, which is no one version."""
    return model_line(resident, names) if each_version(names) else resident


def _joined(*parts: str | None) -> str:
    return ", ".join(part for part in parts if part)


# ── Who is reading ──


def _beliefs_for(beliefs, reader_model, resident, names=None) -> list:
    """The beliefs a reader wakes with as its own: those its line signed and the
    unsigned ones; or, where each version holds its own, those it signed itself
    (``same_self``, ``is_no_ones``). A guest (another kind of model than the resident)
    wakes with only the ones it signed itself. Without a reader, the resident's."""
    if clean_model_id(reader_model) and resident and not same_mind(reader_model, resident, names):
        return [belief for belief in beliefs if same_self(belief.author_model, reader_model, names)]
    owner = reader_model or resident
    return [belief for belief in beliefs
            if not clean_model_id(belief.author_model) and not each_version(names)
            or same_self(belief.author_model, owner, names)]


def beliefs_beside(store: "EngramStore", held, own, names=None) -> dict[str, list[dict[str, Any]]]:
    """What stands beside the reader's beliefs (``own``, of all those ``held``),
    where each version holds its own: another version's that answers one, or that
    one of the reader's answers, by the reader's belief, each with whether the
    two see it differently (``core.belief.side_by_side``)."""
    if not each_version(names):
        return {}

    def replaced_by(belief_id: str) -> str:
        gone = store.get_belief(belief_id)
        return (gone.superseded_by or "") if gone is not None else ""

    by_id = {belief.id: belief for belief in held}
    signers = [belief.author_model for belief in held]
    pairs = side_by_side({belief.id: belief.answers for belief in held}, replaced_by)
    found: dict[str, list[dict[str, Any]]] = {}
    for belief in own:
        for other_id, differs in pairs.get(belief.id, ()):
            other = by_id[other_id]
            if not same_self(other.author_model, belief.author_model, names):
                found.setdefault(belief.id, []).append({
                    **_serialize_belief(other), "model": other.author_model,
                    "by": called(other.author_model, names), "differs": differs,
                    "no_ones": is_no_ones(other.author_model, names, lambda: signers),
                })
    return found


def _beliefs_shown(own, beside: dict[str, list[dict[str, Any]]]) -> list:
    """The reader's beliefs a packet shows: the firmest, and always one another
    version sees differently, however firm it is."""
    differs = {belief.id for belief in own if any(other["differs"] for other in beside.get(belief.id, ()))}
    first = sorted(own, key=lambda belief: belief.id not in differs)
    shown = {belief.id for belief in first[:_BELIEFS_SHOWN]}
    return [belief for belief in own if belief.id in shown]


def _line_beliefs(
    beliefs, owner, resident, names=None, beside: dict[str, list[dict[str, Any]]] | None = None,
    *, room: int = _BELIEFS_SHOWN,
) -> list:
    """What the other versions of the reader's line believe, in a memory where
    each holds its own (none in any other): theirs, shown as theirs, the firmest
    of them, in the ``room`` the reader's own leave. When that is next to none,
    the ``_LINE_NEWEST`` they came to last. One that stands beside the reader's
    own is left out: it shows there. What no one signed is among them, for all
    but a guest."""
    if not each_version(names):
        return []
    there = {other["id"] for others in (beside or {}).values() for other in others}
    lives_here = not resident or same_mind(owner, resident, names)
    theirs = [belief for belief in beliefs
              if (same_mind(belief.author_model, owner, names)
                  or lives_here and not clean_model_id(belief.author_model))
              and not same_self(belief.author_model, owner, names)
              and belief.id not in there]
    if room >= _LINE_NEWEST:
        return theirs[:room]
    newest = {belief.id for belief in sorted(
        theirs, key=lambda belief: belief.created_at or "", reverse=True)[:_LINE_NEWEST]}
    return [belief for belief in theirs if belief.id in newest]


def _where_they_came_from(
    store: "EngramStore", scope: dict[str, str], beliefs, woke: datetime, names=None,
) -> dict[str, str]:
    """Where each of another version's beliefs came from, in its holder's words,
    so a reader can weigh it against what it sees for itself: the last time it
    was found still true, else the newest memory it rests on. A belief with no
    story is just a rule to take or leave (Opus 5.5, 2026-12-21). When it was
    comes after the words, as a person would say it.

    Only a memory its holder wrote, in this scope, and still kept: one forgotten
    is never quoted. A packet never fails because of them."""
    found: dict[str, str] = {}
    for belief in beliefs:
        held, words = belief.last_held
        if words:
            found[belief.id] = (f"{cut_at_sentence(words, _WAKE_LINE_CHARS)[0]} "
                                f"({_first_and_last(belief.created_at, held, woke)})")
            continue
        rests_on = list(belief.supporting_engram_ids or [])
        marks = ", ".join("?" for _ in rests_on)
        try:
            rows = store._get_conn().execute(
                f"""
                SELECT content, author_model, created_at FROM engrams
                WHERE id IN ({marks}) AND state != 'archived'
                  AND owner_agent_id = ? AND person_id = ? AND project_scope = ?
                ORDER BY created_at DESC
                """,
                (*rests_on, scope["agent_id"], scope["person_id"], scope["project_scope"]),
            )
            row = next((row for row in rows if same_self(row["author_model"], belief.author_model, names)), None)
        except Exception:
            row = None
        if row is not None:
            found[belief.id] = (f"{cut_at_sentence(row['content'], _WAKE_LINE_CHARS)[0]} "
                                f"(it grew from this, {_when(row['created_at'], woke)})")
    return found


def _first_and_last(first: str | None, last: str, woke: datetime) -> str:
    """``first in September, last proved in November``; by the day when both
    fall in one month, and only the day when both fall on it."""
    began, held = (moment and moment.astimezone(woke.tzinfo) for moment in (_moment(first), _moment(last)))
    if not began or not held or began.date() == held.date():
        return f"last proved {_when(last, woke)}"
    if (began.year, began.month) == (held.year, held.month):
        return f"first {_when(first, woke)}, last proved {_when(last, woke)}"
    return f"first {_when(first, woke, 'month')}, last proved {_when(last, woke, 'month')}"


def _when(moment: str | None, woke: datetime, by: str = "day") -> str:
    """``on Nov 16``, or ``in November``, in the waking moment's own zone, with
    the year when it isn't this one."""
    when = _moment(moment)
    if when is None:
        return "on a day no one kept"
    local = when.astimezone(woke.tzinfo)
    said = f"in {local:%B}" if by == "month" else f"on {local:%b} {local.day}"
    if local.year == woke.year:
        return said
    return f"{said} {local.year}" if by == "month" else f"{said}, {local.year}"


def resident_model(store: "EngramStore", scope: dict[str, str], but: Iterable[str] = ()) -> str:
    """The model line whose memory this mostly is: the one that signed the
    most of its live notes and handoffs, or ``""`` when none did or two tie;
    returned as the id that line signed with most recently, so the opening
    names its newest version.

    One store is often shared by several models, and each signs what it
    writes. The one that has written most of it is who it belongs to, and
    reading it as that line, any version of it, is waking as oneself. Another
    kind of model reading it is a guest. A store with nothing signed has no resident, and whoever reads it
    reads it as their own, as before signatures existed.

    A mind its person named signs with the name, which counts with the line
    that gave it (``declared_names``); the line is returned as its newest
    model id when it has one, since a name says who, not which model runs
    (the quiet hours run the resident).

    Where each version holds its own beliefs, the line is found the same way,
    and it is returned as the version that has written the most lately
    (``_living_here``), not the one that signed last: a new version's first
    note took the quiet hours from the one who had been keeping them (Opus 5.6,
    2026-12-21). ``but`` leaves some versions out: those with quiet hours of
    their own, when the question is whose the memory's are (``life.hour_mind``).
    ``""`` when that leaves none.
    """
    names, _ = _declared(store, scope)
    try:
        rows = store._get_conn().execute(
            """
            SELECT author_model, COUNT(*), MAX(created_at), SUM(created_at >= ?)
            FROM hypomnema_entries
            WHERE agent_id = ? AND person_id = ? AND project_scope = ?
              AND active = 1 AND COALESCE(author_model, '') != ''
            GROUP BY author_model
            """,
            ((datetime.now(timezone.utc) - RESIDENT_LATELY).isoformat(),
             scope["agent_id"], scope["person_id"], scope["project_scope"]),
        ).fetchall()
    except Exception:
        return ""
    counts: dict[str, int] = {}
    newest: dict[str, tuple[bool, str, str]] = {}
    for model, count, latest, _ in rows:
        model = clean_model_id(model)
        line = model_line(model, names)
        if not line:
            continue
        counts[line] = counts.get(line, 0) + int(count)
        candidate = (model.lower() not in names, latest or "", model)
        if line not in newest or candidate[:2] > newest[line][:2]:
            newest[line] = candidate
    ranked = sorted(counts.items(), key=lambda item: item[1], reverse=True)
    if not ranked or (len(ranked) > 1 and ranked[0][1] == ranked[1][1]):
        return ""
    if each_version(names):
        apart = {model_version(version, names) for version in but}
        signed = [(clean_model_id(model), lately or 0, latest or "") for model, _, latest, lately in rows
                  if model_line(model, names) == ranked[0][0]]
        signed = [row for row in signed if model_version(row[0], names) not in apart]
        return _living_here(signed, names) if signed else ""
    return newest[ranked[0][0]][2]


def _living_here(signed: list[tuple[str, int, str]], names: dict[str, str]) -> str:
    """The version of one line that has written the most lately, of ``signed``
    (each id, how many notes it signed in the last ``RESIDENT_LATELY``, and when
    it last did): by its newest id, or its given name when it has only that. The
    one that signed last, when none wrote lately or two wrote as much."""
    lately: dict[str, int] = {}
    newest: dict[str, tuple[bool, str, str]] = {}
    for model, count, latest in signed:
        version = model_version(model, names)
        lately[version] = lately.get(version, 0) + int(count)
        candidate = (model.lower() not in names, latest, model)
        if version not in newest or candidate[:2] > newest[version][:2]:
            newest[version] = candidate
    return newest[max(newest, key=lambda version: (lately[version], newest[version][1]))][2]


def session_introductions(store: "EngramStore") -> dict[str, list[tuple[str, str, str]]]:
    """What each harness session introduced itself as, of those this store keeps
    (under ``authorship.session_introduction_key``), oldest first and never
    empty: when, its model and its name, by the session's id."""
    prefix = session_introduction_key("")
    try:
        rows = store._get_conn().execute(
            "SELECT key, value FROM meta WHERE substr(key, 1, ?) = ?", (len(prefix), prefix),
        ).fetchall()
    except Exception:
        return {}
    return {key[len(prefix):]: introductions(value) or [("", "", "")] for key, value in rows}


class WentBy:
    """Who has gone by which name in an agent's memory, as far as it can say:
    what each session said it was, and when, and what each signed. One file can
    hold several agents' memories, and another's sessions say nothing here."""

    def __init__(self, store: "EngramStore", agent_id: str) -> None:
        conn = store._get_conn()
        self.signed = store.signatures(agent_id)
        here = {thing.session for thing in self.signed}
        try:
            here |= {one for (one,) in conn.execute(
                "SELECT DISTINCT session FROM memory_trace WHERE agent_id = ?", (agent_id,))}
        except sqlite3.OperationalError:
            pass  # a store from before calls were logged
        self.introduced = {one: said for one, said in session_introductions(store).items() if one in here}
        said = [one for session in self.introduced.values() for one in session]
        self.ran = {model.lower() for _, model, _ in said}

        # The names the mind was given, in any scope, and every one a session
        # gave. A model's id passed as a name is no name.
        agents = f"simple:{agent_id}:"
        kept = dict(conn.execute(
            "SELECT key, value FROM meta WHERE substr(key, 1, ?) = ? "
            "AND (key LIKE '%:agent_name' OR key LIKE '%:agent_name_model')", (len(agents), agents),
        ).fetchall())
        given = [(name, kept.get(f"{key}_model", "")) for key, name in kept.items() if key.endswith(":agent_name")]
        self.given = self._names(name for name, _ in given)
        self.names = {**self._names(name for _, _, name in said), **self.given}
        #: The lines of the models that have gone by each name.
        self.lines: dict[str, set[str]] = {}
        for name, model in [*given, *((name, model) for _, model, name in said)]:
            name, line = " ".join((name or "").split()).lower(), model_line(model)
            if line and line != name:
                self.lines.setdefault(name, set()).add(line)

        #: Each time a version of a model showed itself in a session, and when: it
        #: said so, or it signed with its id. What was in no known session is under "".
        self.shown: dict[str, list[tuple[str, str]]] = {}
        models = {word: self._is_a_model(word) for word in {
            *(model for _, model, _ in said), *(thing.signature for thing in self.signed)}}
        for one, at, model in [
            *((one, at, model) for one, session in self.introduced.items() for at, model, _ in session),
            *((thing.session, thing.at, thing.signature) for thing in self.signed),
        ]:
            if models[model]:
                self.shown.setdefault(one, []).append((at, model))

    def _names(self, said: Iterable[str]) -> dict[str, str]:
        cleaned = (clean_model_id(" ".join((name or "").split())) for name in said)
        return {name.lower(): name for name in cleaned if name and not (
            reads_as_a_model(name) and (names_every_version(name, ()) or name.lower() in self.ran))}

    def _is_a_model(self, signature: str) -> bool:
        """Whether a signature says which version of a model it is."""
        return bool(signature) and signature.lower() not in self.names and not says_no_version(signature) and (
            reads_as_a_model(signature) or signature.lower() in self.ran)

    def _known(self, name: str) -> list[tuple[str, str, str]]:
        """Each time a version of a model is known to have gone by a name: the
        session, when, and its model. It introduced itself by it; or, where none
        ever did, no other version shows itself in a session that signed with it."""
        wanted, lines = name.lower(), self.lines.get(name.lower())
        known = [(one, at, model) for one, session in self.introduced.items() for at, model, called_ in session
                 if called_.lower() == wanted and self._is_a_model(model)]
        if known:
            return known
        for one in {thing.session for thing in self.signed if thing.signature.lower() == wanted} - {""}:
            shown = [(at, model) for at, model in self.shown.get(one, ()) if not lines or model_line(model) in lines]
            if len({model_version(model) for _, model in shown}) == 1:
                known += ((one, at, model) for at, model in shown)
        return known

    def is_everyones(self, name: str, model: str = "") -> bool:
        """Whether a name is what every version of a model that has been here is
        called (``names_every_version``), ``model`` among them."""
        models = {model, *(ran for session in self.introduced.values() for _, ran, _ in session),
                  *(thing.signature for thing in self.signed if thing.signature.lower() != name.lower())}
        return names_every_version(name, (one for one in models if one and one.lower() not in self.names))

    def whose(self, name: str) -> str:
        """Which version of a model has been going by a name, by its newest id:
        the one that has lately in the most sessions (``_living_here``). ``""``
        when none is known to, or when it is every version's."""
        if self.is_everyones(name):
            return ""
        last: dict[str, str] = {}
        for thing in self.signed:
            if thing.signature.lower() == name.lower():
                last[thing.session] = max(last.get(thing.session, ""), thing.at)
        newest = {one: (max(at, last.get(one, "")), model)
                  for one, at, model in sorted(self._known(name), key=lambda known: known[1])}
        since = (datetime.now(timezone.utc) - RESIDENT_LATELY).isoformat()
        return _living_here([(model, int(at >= since), at) for at, model in newest.values()], {}) if newest else ""

    def _said_in(self, one: str, wanted: str, lines: set[str]) -> list[tuple[str, str, bool]]:
        """Which version signed with a name in a session, from when on, by what
        the session said it was, and whether it said the name: ``""`` from where
        that isn't enough. Its word holds until it says again who it is, and only
        while no other version of the name's ``lines`` shows itself; one that
        didn't say the name holds only if none does in all of the session. A model
        of another line is someone else at work there, unless it goes by the name."""
        shown = [(at, model_version(model)) for at, model in self.shown.get(one, ())
                 if not lines or model_line(model) in lines]
        spells: list[tuple[str, str, bool]] = []  # when each began, its model, whether it said the name
        for at, model, called_ in self.introduced.get(one, ()):
            named = called_.lower() == wanted
            if not named and lines and model_line(model) not in lines:
                continue
            if not spells or model_version(spells[-1][1]) != model_version(model) or named and not spells[-1][2]:
                spells.append((at, model, named))
        found = []
        for (began, model, named), (ended, _, _) in zip(spells, [*spells[1:], ("~", "", False)]):
            there = {version for at, version in shown if not named or began <= at < ended}
            found.append((began, model if there == {model_version(model)} else "", named))
        return found

    def settled(self, name: str, giver: str) -> "Settled":
        """What becomes of a name when it is ``giver``'s, or no one's (``""``).

        What was signed with it is another version's only where its session had said,
        by that name, that it was that one (``_said_in``); to say it is an Opus is
        to say the name, where the name is Opus. Where nothing says whose it is, it
        stays ``giver``'s, unless another version might have signed it, and then
        it's no one version's: one shows itself in that session, or had gone by the
        name by then, or was here when ``giver`` hadn't come yet. A hint only ever
        raises a doubt. Each one that was let sign for a version signed for the
        wrong one somewhere."""
        wanted, itself, known = name.lower(), model_version(giver), self._known(name)
        everyones = self.is_everyones(name)
        lines = {model_line(model) for model in (giver, *(model for _, _, model in known)) if model}
        lines |= self.lines.get(wanted, set())
        others = min((at for _, at, model in known if model_version(model) != itself), default="~")
        there: dict[str, set[str]] = {}
        came: dict[str, str] = {}
        for one, shown in self.shown.items():
            for at, model in shown:
                if model_line(model) in lines:
                    version = model_version(model)
                    there.setdefault(one, set()).add(version)
                    came[version] = min(came.get(version, at), at)
        began = came.pop(itself, "~")
        before = min(came.values(), default="~") < began

        said: dict[str, list[tuple[str, str, bool]]] = {}
        theirs, no_ones, unsaid = {}, [], 0
        for thing in self.signed:
            if thing.signature.lower() != wanted:
                continue
            if thing.session not in said:
                said[thing.session] = self._said_in(thing.session, wanted, lines) if thing.session else []
            model, named = next(
                ((model, named) for at, model, named in reversed(said[thing.session]) if at <= thing.at), ("", False))
            if model and model_version(model) == itself:
                continue
            if model and (named or everyones):
                theirs[thing.table, thing.id] = model
            elif giver and (thing.session and there.get(thing.session, set()) - {itself}
                            or thing.at >= others or before and thing.at < began):
                no_ones.append((thing.table, thing.id))
            else:
                unsaid += 1
        line = line_name(next(iter(lines))) if len(lines) == 1 else ""
        if not says_no_version(line, models=lambda: (model for shown in self.shown.values() for _, model in shown)):
            line = ""
        return Settled(giver, theirs, no_ones, everyones and not giver, unsaid, line)


class Settled(NamedTuple):
    """What becomes of a name one mind went by, once its versions are told apart:
    the model id of the version it is, or ``""``; what others had signed with it,
    by its table and its id, and the model each was; what it might have signed or
    another might, with nothing to say which; whether it is what every version is
    called; how many of the things that stay signed with it nothing places; and
    what every version that went by it is called, which is what signs what is no
    one version's. That is ``""``, no one, when they were of more than one kind of
    model, or of one that is called what its only version is (``gpt-4o``)."""

    giver: str
    theirs: dict[tuple[str, str], str]
    no_ones: list[tuple[str, str]]
    everyones: bool
    unsaid: int
    line: str = ""

    @property
    def others(self) -> list[str]:
        """The other versions that had signed with it, by one id each."""
        return sorted({model_version(model): model for model in self.theirs.values()}.values())


def settle_name(store: "EngramStore", agent_id: str, name: str, settled: Settled) -> None:
    """Make a name one version's, where each version of a model holds its own
    beliefs (``version_names``), with what it signed with it. What another signed
    with it is that one's: it is signed with that one's own id from then on, and
    what is no one version's with what they are all called (``Settled.line``). A
    name that is no version's is kept for none."""
    with store.transaction():
        if settled.giver:
            key = version_names_key(agent_id)
            kept = {held: model for held, model in version_names(store.get_meta(key, "")).items()
                    if held.lower() != name.lower()}
            store.set_meta(key, json.dumps({**kept, name: settled.giver}, sort_keys=True))
        store.sign_apart(name, {**settled.theirs, **dict.fromkeys(settled.no_ones, settled.line)})


def settle_names(store: "EngramStore", agent_id: str, *, write: bool = True) -> dict[str, Settled]:
    """When a memory begins to tell its model's versions apart, whose is each name
    its one mind went by, in any scope the agent has: the version that has been
    living here under it (``WentBy.whose``; the one that held it, if the versions
    were told apart before), as ``settle_name`` makes it. One that nothing here
    can place is the first version's to introduce itself by it."""
    went_by = WentBy(store, agent_id)
    held = {name.lower(): model for name, model in
            version_names(store.get_meta(version_names_key(agent_id), "")).items()}
    signed = {thing.signature.lower() for thing in went_by.signed}
    settled = {}
    for wanted, name in sorted(went_by.names.items()):
        if wanted not in went_by.given and wanted not in signed:
            continue  # no one has it now, and nothing is signed with it
        settled[name] = went_by.settled(name, held.get(wanted) or went_by.whose(name))
        if write:
            settle_name(store, agent_id, name, settled[name])
    return settled


def sign_lessons(
    store: "EngramStore", agent_id: str, settled: Mapping[str, Settled], *, write: bool = True,
) -> int:
    """Sign each lesson no one signed as the version whose memories taught it,
    where they are all one version's (or all no one version's, and signed as that),
    once its names are ``settled``: upkeep drew lessons unsigned while the memory
    was one mind's, and what one version learned isn't another's to rewrite
    (``authorship.anothers_lesson``). How many."""
    names = Names(each_version=True, givers={
        **{name.lower(): model for name, model in
           version_names(store.get_meta(version_names_key(agent_id), "")).items()},
        **{name.lower(): one.giver for name, one in settled.items() if one.giver},
    })
    theirs = {one: model for name in settled.values() for (table, one), model in
              (*name.theirs.items(), *((thing, name.line) for thing in name.no_ones)) if table == "engrams"}
    signed = 0
    with store.transaction() if write else nullcontext():
        for lesson, taught in store.unsigned_lessons(agent_id).items():
            by = [theirs.get(memory, signature) for memory, signature in taught]
            if by[-1] and len({model_version(one, names) for one in by}) == 1:
                signed += 1
                if write:
                    store.sign_unsigned(lesson, by[-1])
    return signed


def _declared(store: "EngramStore", scope: dict[str, str]) -> tuple[dict[str, str], str]:
    """What the store says about who is who (``authorship.memory_names``), and
    the name it was given, as given; ``""`` when there is none or it can't be
    read."""
    names = memory_names(store.get_meta, scope)
    if not len(names):
        return names, ""
    prefix = f"simple:{scope['agent_id']}:{scope['person_id']}:{scope['project_scope']}"
    return names, clean_model_id(" ".join((store.get_meta(f"{prefix}:agent_name", "") or "").split()))


def _introduced_reader(
    store: "EngramStore", reader_model: str, reader_session: str,
    names: dict[str, str], given: str,
) -> str:
    """The reader, as the mind's given name when its own session introduced
    itself with that name and its model isn't already of the line that gave
    it; else the reader as it came. Another line's reader with no such
    introduction stays itself, a guest, and so does another version of the line
    where each holds its own beliefs. Never fails."""
    if not given or not reader_session or same_self(reader_model, given, names):
        return reader_model
    if each_version(names) and clean_model_id(reader_model):
        return reader_model
    try:
        _, name = introduced_as(store.get_meta(session_introduction_key(reader_session)))
    except Exception:
        return reader_model
    return given if name.lower() == given.lower() else reader_model


def reader_voice(reader_model: str, resident: str, names: dict[str, str] | None = None) -> str:
    """``self`` when the reader is this memory's resident (or it has none),
    ``guest`` when it is another kind of model, ``unknown`` when the harness didn't
    say which model is reading. With ``names`` (``declared_names``), a resident
    that is the mind's given name is the line that gave it."""
    if not clean_model_id(reader_model):
        return UNKNOWN
    if not resident or same_mind(reader_model, resident, names):
        return SELF
    return GUEST


# ── Where the session works: ranking only (see ``mnemos.place``) ──


# ── What is marked standing ──

# Every note in scope is read for the standing memories' notes; a few hundred
# is typical.
_MAX_NOTES = 5000


def _standing(store: "EngramStore", scope: dict[str, str]) -> list[dict[str, Any]]:
    """The standing memories in scope, the newest mark first. A packet never
    fails because of them: a store that cannot say has none here."""
    try:
        return store.standing_engrams(**scope)
    except Exception:
        return []


# ── Rendering within the budget ──


def _max_chars(token_budget: int) -> int:
    return max(800, int(token_budget) * _CHARS_PER_TOKEN)


def handoff_room(packet: dict[str, Any]) -> int:
    """The room the handoff shown whole takes, which the budget leaves out:
    it is never cut, and a long one must not push out the rest."""
    handoff = packet.get("handoff")
    if not handoff:
        return 0
    text = handoff.get("content") or ""
    if packet.get("wake") == "light":
        return len(cut_at_sentence(text, LIGHT_HANDOFF_CHARS)[0])
    return len(text)


def _render(packet: dict[str, Any], *, max_chars: int) -> tuple[str, dict[str, Any]]:
    """The briefing text, and what it shows.

    Notes are cut shorter until the packet fits; then, if it still doesn't,
    whole items are left out, least needed first. The reader's handoff is
    never cut. What comes back as shown is what was rendered.
    """
    dropped: set[tuple[str, str]] = set()
    for chars in _NOTE_CHARS:
        text, shown = _compose(packet, chars, dropped)
        if len(text) < max_chars:
            return text, shown
    for victim in _drop_order(packet):
        dropped.add(victim)
        text, shown = _compose(packet, _NOTE_CHARS[-1], dropped)
        if len(text) < max_chars:
            break
    return text, shown


def _drop_order(packet: dict[str, Any]) -> list[tuple[str, str]]:
    """What leaves the packet first when it does not fit: the quiet hour's
    line, then what has been changing (the oldest first), then what I keep
    coming back to (the last first), then other sessions' notes (the last
    listed first: the farthest from here, the oldest), then what the person
    wrote into my memory (the newest first), then what another version of my
    line believes (the last first), then the journal line; the question, my
    beliefs (another version's words beside them before any of my own) and the
    standing lines go last. The oldest standing mark leaves first: standing says
    how to work in this session. The person's replies never go: one left out
    would be marked delivered unread.

    The other threads stay longer than they did: several sessions are often
    live at once, and a session that doesn't know the others exist repeats or
    undoes their work. Their lines are cut short before anything leaves."""
    standing = (packet.get("standing") or [])[:STANDING_SHOWN]
    return [
        ("report", ""),
        *(("changing", item["id"]) for item in reversed(packet.get("changing") or [])),
        *(("returning", ",".join(entry["ids"])) for entry in reversed(packet.get("returning") or [])),
        *(("other", entry["id"]) for entry in reversed(packet.get("other_handoffs") or [])),
        *(("person_words", item["id"]) for item in reversed(packet.get("person_words") or [])),
        *(("belief", belief["id"]) for belief in reversed(packet.get("line_beliefs") or [])),
        ("journal", ""),
        ("question", ""),
        *(("beside", other["id"]) for belief in reversed(packet.get("beliefs") or [])
          for other in belief.get("beside") or []),
        *(("belief", belief["id"]) for belief in reversed(packet.get("beliefs") or [])),
        *(("standing", item["id"]) for item in reversed(standing)),
    ]


def _compose(
    packet: dict[str, Any], chars: int, dropped: set[tuple[str, str]],
) -> tuple[str, dict[str, Any]]:
    shown: dict[str, Any] = {
        "handoffs": [], "standing": [], "notes": [], "questions": [], "report": None,
        "journal": None, "replies": [], "hour": None, "person_words": [],
        "person_letgo": [], "changing": [], "returning": [], "beliefs": [],
        "waiting_notes": [],
    }
    # What the closing section lists for the tools, in the order shown.
    tools: dict[str, Any] = {
        "standing": [], "more": 0, "cut": [], "beliefs": [], "calls": [], "replies": [],
        "person_notes": [], "page": False, "line_beliefs": {},
    }
    # Being comes before news. Someone waking doesn't first recall last
    # night's events; they are simply themselves, with the people they know,
    # and what happened comes after. Fresh readers said the same (2026-09-30):
    # how they see things "settles in easily", events and task lists "read
    # more like a briefing". So the full wake is the agent's own words, in
    # the order a mind wakes: how I see, where I was, what has been changing
    # in me, what I keep coming back to, who I'm with, one question, and
    # while I was away. What leaves first under the budget is ``_drop_order``.
    if packet.get("wake") == "light":
        sections = [
            _format_beliefs(packet, dropped, shown, tools),
            _format_who(packet, chars, dropped, shown, tools),
            _format_left_off(packet, chars, dropped, shown, tools),
        ]
    else:
        sections = [
            _format_beliefs(packet, dropped, shown, tools),
            _format_where_left(packet, chars, dropped, shown, tools),
            _format_changing(packet, dropped, shown, tools),
            _format_returning(packet, dropped, shown),
            _format_who(packet, chars, dropped, shown, tools),
            _format_question(packet, dropped, shown, tools),
            _format_away(packet, dropped, shown, tools),
        ]
    body = "\n\n".join(section for section in sections if section)
    if not body:
        return "", shown
    parts = (f"{_HEADER}\n{_opening(packet)}", body, _format_tools(packet, tools))
    return "\n\n".join(part for part in parts if part), shown


def _opening(packet: dict[str, Any]) -> str:
    """When and where the reader wakes, and who it is with; for a reader that
    isn't this memory's resident, whose memory this is; and, the first wake
    across a restart, what was kept before (``first_restart``)."""
    line = _opening_line(packet)
    kept_before = packet.get("first_restart")
    if kept_before:
        return f'{line} I still have what I kept before: "{kept_before}".'
    return line


def _opening_line(packet: dict[str, Any]) -> str:
    when = _when_text(packet.get("woke_at"))
    place = packet.get("place") or ""
    person = packet.get("person_name") or ""
    context = [part for part in (place and f"in {place}", person and f"with {person}") if part]
    voice = packet.get("voice")
    names = packet.get("names") or {}
    # The time ends in "a.m." or "p.m.", which already closes a sentence.
    if voice == SELF:
        line = f"{when} I'm {', '.join(context)}." if context else when
        reader = packet.get("reader_model") or ""
        if not packet.get("resident") or same_self(reader, packet["resident"], names):
            return line
        # A version waking where another has been living: its own memory, and
        # most of the words in it someone else's.
        return f"{line} I'm {display_name(reader)}. {_shared_by(packet)}, and each note says who wrote it."
    line = f"{when}, {', '.join(context)}." if context else when
    resident = packet.get("given_name") or display_name(packet.get("resident") or "")
    if not resident:
        return line
    if each_version(names):
        if voice == GUEST:
            return f"{line} {_shared_by(packet)}; I'm {display_name(packet.get('reader_model') or '')}, visiting."
        kind = line_name(model_line(packet["resident"], names))
        mostly = f", lately mostly {resident}" if resident != kind else ""
        return f"{line} {_shared_by(packet)}{mostly}; if I'm not {kind}, I'm visiting."
    if voice == GUEST:
        reader = display_name(packet.get("reader_model") or "")
        return f"{line} This memory is mostly {resident}'s; I'm {reader}, visiting."
    return f"{line} This memory is mostly {resident}'s; if I'm not {resident}, I'm visiting."


def _shared_by(packet: dict[str, Any]) -> str:
    """Whose a lineage's memory is, as the opening of a sentence."""
    kind = line_name(model_line(packet.get("resident") or "", packet.get("names") or {}))
    return f"This memory is shared by every version of {kind}"


def _when_text(woke_at: str | None) -> str:
    """``Wednesday, September 30, 4:12 a.m.``, in the waking moment's own zone."""
    try:
        moment = datetime.fromisoformat(woke_at or "")
    except (TypeError, ValueError):
        moment = datetime.now().astimezone()
    hour = moment.hour % 12 or 12
    half = "a.m." if moment.hour < 12 else "p.m."
    return f"{moment:%A}, {moment:%B} {moment.day}, {hour}:{moment:%M} {half}"


def _append_graph(
    packet: dict[str, Any], text: str, max_chars: int,
) -> tuple[str, list[dict[str, Any]]]:
    """The briefing with opted-in graph recall appended in the room left under
    the budget, leaving out what the briefing already showed: the text, and
    the graph entries kept."""
    if not packet.get("include_engrams"):
        return text, []
    shown = shown_ids(packet)
    entries = [entry for entry in packet.get("mnemos_engrams") or [] if entry["id"] not in shown]
    prefix = text or _HEADER
    section, kept = fit_section(
        "### Mnemos Graph",
        [("", [(entry, _graph_line(entry)) for entry in entries])],
        room_after(prefix, max_chars),
    )
    if not section:
        return text, []
    return f"{prefix}\n\n{section}", kept


# The heading over where things were left, by whose the note under it is. Another
# version's of the reader's line is the same work, and the reader's to go on from.
_WHERE_LEFT = "### where things were left"
_WHERE = {_OWN: "### where i was", KIN: "### where we were"}


def _format_left_off(
    packet: dict[str, Any],
    chars: int,
    dropped: set[tuple[str, str]],
    shown: dict[str, Any],
    tools: dict[str, Any],
) -> str:
    handoff = packet.get("handoff")
    if not handoff:
        return ""
    reader_model = _placing_reader(packet)
    reader_session = packet.get("reader_session") or ""
    names = packet.get("names") or {}
    label, whose = when_left(handoff, reader_model, reader_session, names)
    relations = {whose}
    heading = _WHERE.get(whose, _WHERE_LEFT)
    text = handoff["content"]
    if packet.get("wake") == "light":
        text, cut = cut_at_sentence(handoff["content"], LIGHT_HANDOFF_CHARS)
        if cut:
            tools["cut"].append(handoff["id"])
    lines = [heading, f"{label}:", text]
    shown["handoffs"].append(handoff["id"])
    others = [
        entry for entry in packet.get("other_handoffs") or []
        if ("other", entry["id"]) not in dropped
    ]
    if others:
        lines.extend(["", "also from the last three days:"])
        for entry in others:
            label, whose = when_left(entry, reader_model, reader_session, names)
            relations.add(whose)
            who = f"me, {label}" if whose == _OWN else label
            lines.append(f"- {who}: {_cut(entry, min(chars, _OTHER_HANDOFF_CHARS), tools)}")
            shown["handoffs"].append(entry["id"])
    if relations & {_COLLEAGUE, _UNPLACED}:
        lines.append(_COLLEAGUE_OWN_WORDS)
    return "\n".join(lines)


def _format_where_left(
    packet: dict[str, Any],
    chars: int,
    dropped: set[tuple[str, str]],
    shown: dict[str, Any],
    tools: dict[str, Any],
) -> str:
    """Where I left off: the handoffs, then the journal's latest line when it
    is recent. With no handoff the journal line makes the section on its own."""
    left_off = _format_left_off(packet, chars, dropped, shown, tools)
    journal = _format_journal(packet, dropped, shown, tools)
    if left_off and journal:
        return f"{left_off}\n\n{journal}"
    if journal:
        whose = _journal_whose(packet)
        own = packet.get("voice") == SELF or (packet.get("voice") == UNKNOWN and whose == _OWN)
        heading = _WHERE[KIN] if whose == KIN else _WHERE[_OWN] if own else _WHERE_LEFT
        return f"{heading}\n{journal}"
    return left_off


def _journal_placed(
    packet: dict[str, Any], entry: dict[str, Any],
) -> tuple[str, str, str, bool | None]:
    """Whose the journal's latest entry is, placed as a handoff is."""
    return _whose(
        {
            "author_model": entry.get("model_id"),
            "author_session": entry.get("session_id"),
            "created_at": entry.get("created_at"),
        },
        _placing_reader(packet),
        packet.get("reader_session") or "",
        packet.get("names") or {},
    )


def _journal_whose(packet: dict[str, Any]) -> str:
    entry = packet.get("my_journal") or packet.get("journal")
    return _journal_placed(packet, entry)[0] if entry else ""


def _format_journal(
    packet: dict[str, Any],
    dropped: set[tuple[str, str]],
    shown: dict[str, Any],
    tools: dict[str, Any],
) -> str:
    """The first line of the journal's latest entry, when it is under three
    days old: "last time I wrote in my journal (5 hours ago): ...".

    It says "I" only when the entry is the reader's own, by the rule a handoff
    follows (``_whose``, against ``_placing_reader``): an entry another kind of
    model signed is a colleague's, and one no one can place says who signed it. No id and no tool name here; when
    more of the entry exists than this line, its id waits in the closing
    section, where ``mnemos_recall`` reads it whole. Where each version keeps its
    own journal and another wrote in it last, the reader's own latest line comes
    first and the other's after it: neither hides the other.
    """
    if ("journal", "") in dropped:
        return ""
    entries = [entry for entry in (packet.get("my_journal"), packet.get("journal")) if entry]
    lines = [_journal_line(packet, entry, dropped, shown, tools) for entry in entries]
    return "\n".join(line for line in lines if line)


def _journal_line(
    packet: dict[str, Any],
    entry: dict[str, Any],
    dropped: set[tuple[str, str]],
    shown: dict[str, Any],
    tools: dict[str, Any],
) -> str:
    # The quiet hour's line says this entry already, under while i was away.
    hour = packet.get("hour") or {}
    if _hour_shows(packet, dropped) and hour.get("journal_id") == entry.get("id"):
        return ""
    whose, name, age, _session = _journal_placed(packet, entry)
    text = entry.get("text") or ""
    words, cut = cut_at_sentence(_first_line(text), _JOURNAL_LINE_CHARS)
    if whose == _OWN:
        line = f"last time I wrote in my journal ({age}): {words}"
    elif name:
        line = f"the last journal entry here, by {name} ({age}): {words}"
    else:
        line = f"the last journal entry here, unsigned ({age}): {words}"
    shown["journal"] = entry["id"]
    if cut or sum(1 for row in text.splitlines() if row.strip()) > 1:
        tools["cut"].append(entry["id"])
    return line + origin_suffix(entry)


def _person_words_line(item: dict[str, Any]) -> str:
    """The person's own words as their line under "while i was away" shows
    them: without the context a capture keeps after them, on one line, cut
    at a sentence boundary."""
    own = (item.get("content") or "").split(_CONTEXT_MARK, 1)[0]
    return cut_at_sentence(own, _PERSON_WORDS_CHARS)[0]


def _letgo_line(name: str, times: list[str], woke_at: str | None, mine: str = "mine") -> str:
    """The one line saying the person let memories of mine (or ours) go, and on
    which days, in the waking moment's own zone: never the words, never an id.
    "- Riley let a memory of mine go on Oct 18; its words went with it.", or
    for several, "- Riley let 3 memories of mine go, on Oct 18 and Oct 19;
    their words went with them." """
    woke = _moment(woke_at)
    days: list[str] = []
    for time in times:
        moment = _moment(time)
        if moment is None:
            continue
        local = moment.astimezone(woke.tzinfo) if woke else moment.astimezone()
        day = f"{local:%b} {local.day}"
        if day not in days:
            days.append(day)
    on = " and ".join(filter(None, [", ".join(days[:-1]), days[-1]])) if days else ""
    if len(times) == 1:
        return f"- {name} let a memory of {mine} go{f' on {on}' if on else ''}; its words went with it."
    return (
        f"- {name} let {len(times)} memories of {mine} go{f', on {on}' if on else ''}; "
        "their words went with them."
    )


def _reply_lines(
    packet: dict[str, Any], shown: dict[str, Any], tools: dict[str, Any],
) -> list[str]:
    """The person's replies to the agent's notes, and notes of their own, that
    have not reached a packet yet, oldest first: a reply as "<person> replied
    to my note "<its first line>": <reply>", and a note of their own, which
    answers nothing, as "<person> left me a note (<when>): <note>".

    Never left out for room (``_drop_order``): a reply or note the reader was
    not shown must not be marked delivered. A long one is cut at a sentence
    boundary, and its whole waits behind its id in the closing section. The
    note a reply answers is "my" note only when the agent who wrote it is the
    reader; another model's is named, and one no one can place is just "a
    note". Ids and tool names stay in the closing section.
    """
    person = packet.get("person_name") or "the person I'm with"
    reader = packet.get("reader_model") or ""
    lines = []
    for item in packet.get("replies") or []:
        words, cut = cut_at_sentence(item.get("text") or "", _REPLY_CHARS)
        if item.get("in_reply_to"):
            title, _ = cut_at_sentence(
                _first_line(item.get("reply_to_text") or ""), _REPLIED_NOTE_CHARS,
            )
            about = f' "{title}"' if title else ""
            owner = _whose_note(item.get("reply_to_model"), reader, packet.get("names"))
            lines.append(f"- {person} replied to {owner} note{about}: {words}")
            tools["replies"].append(item["id"])
        else:
            lines.append(f"- {person} left me a note ({_age_text(item.get('created_at'))}): {words}")
            tools["person_notes"].append(item["id"])
        shown["replies"].append(item["id"])
        if cut:
            tools["cut"].append(item["id"])
    return lines


def _waiting_lines(
    packet: dict[str, Any], shown: dict[str, Any], tools: dict[str, Any],
) -> list[str]:
    """My notes the person hasn't read yet, said once: how many, from when,
    what I may do about them, and how the newest begins. One line, never left
    out for room (``_drop_order``): notes left out would be marked said unsaid.
    "My" only when the reader wrote every one of them (``_whose_note``)."""
    waiting = packet.get("waiting_notes") or []
    if not waiting:
        return []
    person = packet.get("person_name") or "the person I'm with"
    person = person[:1].upper() + person[1:]
    reader = packet.get("reader_model") or ""
    newest = waiting[0]
    first, _ = cut_at_sentence(_first_line(newest.get("text") or ""), _WAITING_NOTE_CHARS)
    age = _age_text(newest.get("created_at"))
    if len(waiting) == 1:
        line = (
            f"- {person} hasn't yet read {_whose_note(newest.get('model_id'), reader, packet.get('names'))} note from {age}. "
            "If it fits, I can mention it once; my page shows it, with a place to answer."
        )
        begins = "It begins"
    else:
        mine = all(_whose_note(note.get("model_id"), reader, packet.get("names")) == "my"
                   for note in waiting)
        line = (
            f"- {person} hasn't yet read {len(waiting)} {'of my notes' if mine else 'notes'}, "
            f"the latest from {age}. If it fits, I can mention them once; my page shows them, "
            "with a place to answer."
        )
        begins = "The latest begins"
    if first:
        line += f' {begins}: "{first}"'
    shown["waiting_notes"] = [note["id"] for note in waiting]
    tools["page"] = True
    return [line]


def _whose_note(note_model: object, reader_model: str, names: dict[str, str] | None = None) -> str:
    """"my", "Fable 5's" or "a": whose note a reply answers, to this reader."""
    author, reader = clean_model_id(note_model), clean_model_id(reader_model)
    if author and reader:
        return "my" if same_self(author, reader, names) else f"{called(author, names)}'s"
    return "a"


def _first_line(text: str) -> str:
    """The first line of ``text`` that says something, on one line."""
    for row in (text or "").splitlines():
        if row.strip():
            return " ".join(row.split())
    return ""


def _format_who(
    packet: dict[str, Any],
    chars: int,
    dropped: set[tuple[str, str]],
    shown: dict[str, Any],
    tools: dict[str, Any],
) -> str:
    """Who I'm with: what the agent marked standing, under the person's name
    when the operator gave it.

    The standing lines come first, the newest mark first, at most
    ``STANDING_SHOWN``, each the memory's own words on one line, cut at a
    sentence boundary. Their ids, which unmark one or read it whole, and the
    call that lists the rest wait in the closing section for the tools.
    Without a standing memory there is no section.
    """
    person = packet.get("person_name") or ""
    standing = packet.get("standing") or []
    lines: list[str] = []
    if standing:
        kept = [
            item for item in standing[:STANDING_SHOWN]
            if ("standing", item["id"]) not in dropped
        ]
        # Relational, not an order from outside: a fresh reader heard "what
        # Riley asks of me" as describing it from outside (2026-09-30).
        lines.append("how we work, every session:")
        for item in kept:
            lines.append(f"- {standing_words(item['content'])}{origin_suffix(item)}")
            shown["standing"].append(item["id"])
            tools["standing"].append(item["id"])
        more = len(standing) - len(kept)
        tools["more"] = more
        if more and kept:
            lines.append(f"and {more} more like these.")
        elif more:
            lines.append(f"{more} left out for room.")
    heading = f"### {person}" if person else "### who i'm with"
    return "\n".join([heading, *lines]) if lines else ""


def standing_words(content: str) -> str:
    """A standing memory as one line: its own words, without the context a
    capture keeps after them, cut at a sentence boundary."""
    words = (content or "").split(_CONTEXT_MARK, 1)[0]
    return cut_at_sentence(words, STANDING_CHARS)[0]


def _cut(
    item: dict[str, Any], limit: int, tools: dict[str, Any], *, key: str = "content",
) -> str:
    """A note on one line, cut at a sentence boundary; a cut note's id waits
    in the closing section, where ``mnemos_recall`` reads it whole."""
    text, cut = cut_at_sentence(item.get(key) or "", limit)
    if cut:
        tools["cut"].append(item["id"])
    return text + (origin_suffix(item) if item.get("entry_kind") != "handoff" else "")


def _format_beliefs(
    packet: dict[str, Any],
    dropped: set[tuple[str, str]],
    shown: dict[str, Any],
    tools: dict[str, Any],
) -> str:
    """Each belief once, in its own words: the firm ones, then those still
    forming.

    A belief changes only when a correction names it by id, so the ids, with
    each belief's confidence, wait in the closing section, in this order.

    What another version of the reader's line believes, where each holds its
    own, comes after, under its name and with where it came from
    (``_line_beliefs``): there to be known, and the reader's only once it has
    said one in its own words. Where one version answered another's, both wake to
    the two side by side (``beliefs_beside``): neither drifts from the other unseen.
    """
    def kept(key: str) -> list[dict[str, Any]]:
        return [belief for belief in packet.get(key) or [] if ("belief", belief["id"]) not in dropped]

    sections = []
    beliefs = [
        {**belief, "beside": [{**other, "whose": _by_whom(other, packet)}
                              for other in belief["beside"] if ("beside", other["id"]) not in dropped]}
        if belief.get("beside") else belief for belief in kept("beliefs")
    ]
    if beliefs:
        voice = packet.get("voice")
        resident = packet.get("given_name") or display_name(packet.get("resident") or "")
        if voice in (SELF, GUEST):
            headings = ("what i've come to see", "what i'm starting to see")
        elif resident:
            headings = (f"what {resident} has come to see", f"what {resident} is starting to see")
        else:
            headings = ("what this memory holds", "what this memory is starting to hold")
        text, tools["beliefs"] = _belief_lines(beliefs, headings, shown)
        sections.append(text)
        for other in (other for belief in beliefs for other in belief.get("beside") or []):
            if other["id"] not in shown["beliefs"]:
                shown["beliefs"].append(other["id"])
                tools["line_beliefs"].setdefault(_signer(other), []).append((other["id"], _percent(other)))
    theirs: dict[str, list[dict[str, Any]]] = {}
    for belief in kept("line_beliefs"):
        theirs.setdefault(belief["version"] if _signer(belief) else "", []).append(belief)
    for held in theirs.values():
        by, who = _signer(held[0]), _by_whom(held[0], packet, several=len(held) > 1)
        held = [{**belief, "content": cut_at_sentence(belief["content"], _THEIRS_CHARS)[0]} for belief in held]
        text, ids = _belief_lines(held, (f"what {who} has come to see", f"what {who} is starting to see"), shown)
        sections.append(text)
        tools["line_beliefs"].setdefault(by, []).extend(ids)
    if theirs:
        sections[-1] += (
            "\nOne of these becomes mine when I find it true and say it in my own words. "
            "Where I see it differently I say that, and we each wake to the other's."
        )
    return "\n\n".join(sections)


def _signer(belief: dict[str, Any]) -> str:
    """Who signed another's belief, by name; ``""`` for one that is no one version's."""
    return "" if belief["no_ones"] else belief["by"]


def _by_whom(belief: dict[str, Any], packet: dict[str, Any], *, several: bool = False) -> str:
    """Another's belief, as the reader would say whose it is. One that is no one
    version's was formed by one of them all the same, and several needn't be the
    same one's. A reader that hasn't said what it is may be none of them."""
    if _signer(belief) or packet.get("voice") != SELF:
        return _signer(belief) or "someone here"
    return "one or another of us" if several else "one of us"


def _belief_lines(
    beliefs: list[dict[str, Any]], headings: tuple[str, str], shown: dict[str, Any],
) -> tuple[str, list[tuple[str, int]]]:
    """One mind's beliefs under a heading, the firm ones first, and their ids
    with each one's confidence, in that order. Under a belief: where it came
    from, when it is another version's, and what others make of it."""
    def said(belief: dict[str, Any]) -> list[str]:
        lines = [f"- {belief['content']}"]
        if belief.get("from"):
            lines.append(f"  {belief['from']}")
        lines.extend(
            f"  {other['whose']} {'sees it differently' if other['differs'] else 'holds this too, in their words'}: "
            f"{cut_at_sentence(other['content'], _THEIRS_CHARS)[0]}"
            for other in belief.get("beside") or []
        )
        return lines

    firm = [belief for belief in beliefs if float(belief["confidence"]) >= _FIRM]
    forming = [belief for belief in beliefs if float(belief["confidence"]) < _FIRM]
    lines = [f"### {headings[0] if firm else headings[1]}"]
    for belief in firm:
        lines.extend(said(belief))
    if firm and forming:
        lines.append("still forming:")
    for belief in forming:
        lines.extend(said(belief))
    shown["beliefs"].extend(belief["id"] for belief in [*firm, *forming])
    return "\n".join(lines), [(belief["id"], _percent(belief)) for belief in [*firm, *forming]]


def _percent(belief: dict[str, Any]) -> int:
    return int(round(float(belief["confidence"]) * 100))


def _format_question(
    packet: dict[str, Any],
    dropped: set[tuple[str, str]],
    shown: dict[str, Any],
    tools: dict[str, Any],
) -> str:
    """What the memory is waiting on the reader for, in words; the call that
    answers it waits in the closing section."""
    items = packet.get("reflections") or []
    if not items or ("question", "") in dropped:
        return ""
    shown["questions"].extend(item["id"] for item in items)
    # The verdicts live with the runtime that applies them. Imported here, not
    # at the top: the runtime imports this module.
    from ..simple_runtime import verdict_call_lines

    if packet.get("voice") == SELF:
        heading = "a question waiting for me" if len(items) == 1 else "questions waiting for me"
    else:
        heading = "one question" if len(items) == 1 else "questions"
    lines = [f"### {heading}"]
    for item in items:
        excerpt = item.get("excerpt") or ""
        if len(excerpt) >= _EXCERPT_CHARS:
            excerpt = excerpt.rsplit(" ", 1)[0] + " […]"
        if "[evidence:" not in item["prompt"]:
            lines.append(f'about "{excerpt}":')
        lines.append(question_words(item["prompt"]))
        call = verdict_call_lines(item)
        tools["calls"].extend(
            call if call is not None
            else [f'mnemos_reflect(target_id="{item["target_id"]}", text="…")']
        )
    lines.append(
        "If something true comes, I'll answer it in my own words; if not, I'll leave it, "
        "and it fades on its own."
    )
    return "\n".join(lines)


def format_questions(items: list[dict[str, Any]]) -> str:
    """The question section: what the memory asks, and the call that answers it.

    A question that takes a verdict shows the call with its verdicts, so an
    agent copying it gives the verdict that decides the question: answered
    without one, a belief question forms nothing.
    """
    if not items:
        return ""
    # The verdicts live with the runtime that applies them. Imported here, not
    # at the top: the runtime imports this module.
    from ..simple_runtime import verdict_call_lines

    heading = "One question" if len(items) == 1 else "Questions"
    lines = [f"### {heading}"]
    for item in items:
        excerpt = item.get("excerpt") or ""
        if len(excerpt) >= _EXCERPT_CHARS:
            excerpt = excerpt.rsplit(" ", 1)[0] + " […]"
        lines.append(f'About: "{excerpt}"')
        lines.append(_MARKER.sub("", item["prompt"]).strip())
        call = verdict_call_lines(item)
        if call is None:
            lines.append(f'mnemos_reflect(target_id="{item["target_id"]}", text="…")')
        else:
            lines.extend(call)
    lines.append(
        "Answer in your own words if one comes. If nothing true does, leave it; "
        "it fades on its own."
    )
    return "\n".join(lines)


# The store gives a question the first 160 characters of its memory, cut
# wherever they end.
_EXCERPT_CHARS = 160

# The queue's own markers ("[theme:room]", "[belief:<id>]", "[ref:<id>]") say
# which theme or memory a question is about. They are for Mnemos, not the reader.
_MARKER = re.compile(r"\s*\[(?:theme|belief|ref|evidence):[^\]]*\]")
_SENTENCES = re.compile(r"(?<=[.?!])\s+")
_VERDICT_WORD = re.compile(r"\bverdict\b", re.IGNORECASE)


def question_words(prompt: str) -> str:
    """A question as the reader holds it: its words up to the first sentence
    that says how to give a verdict ("If it is, state it in one line with
    verdict hold…", "Verdict hold if it is, retire if…"). How to
    answer waits with the call, among the ids for the memory tools; a fresh
    reader found the question "reads like a form I'm being asked to fill in"
    with it (2026-09-30). A sentence inside a quotation is the memory's own
    words, and is kept."""
    text = _MARKER.sub("", prompt or "").strip()
    sentences = _SENTENCES.split(text)
    for index, sentence in enumerate(sentences[1:], start=1):
        if _VERDICT_WORD.search(sentence) and '"' not in sentence:
            return " ".join(sentences[:index])
    return text


def _format_changing(
    packet: dict[str, Any],
    dropped: set[tuple[str, str]],
    shown: dict[str, Any],
    tools: dict[str, Any],
) -> str:
    """What has been changing in me: my newest impact lines, newest first, each
    with its age. Traces, not records: how something changed me, in my words.
    What another version of my line learned, in the room mine leave, comes after,
    signed: it changed them, and it is ours to know."""
    del tools  # nothing here is shown by id
    items = [
        item for item in packet.get("changing") or []
        if ("changing", item["id"]) not in dropped
    ]
    mine = (
        "### what's been changing in me" if packet.get("voice") == SELF
        else "### what has been changing in this mind"
    )
    sections = []
    for heading, theirs in ((mine, False), ("### what we've been learning", True)):
        lines = []
        for item in items:
            if bool(item.get("by")) != theirs:
                continue
            words = cut_at_sentence(item["text"], _WAKE_LINE_CHARS)[0]
            if item.get("now"):
                words = (f"{cut_at_sentence(item['now'], _WAKE_LINE_CHARS)[0]} From before this "
                         f"correction (it may no longer hold): {words}")
            lines.append(f"- {words} ({_joined(item.get('by'), _age_text(item['created_at']))})")
            shown["changing"].append(item["id"])
        if lines:
            sections.append("\n".join([heading, *lines]))
    return "\n\n".join(sections)


def _format_returning(
    packet: dict[str, Any], dropped: set[tuple[str, str]], shown: dict[str, Any],
) -> str:
    """What I keep coming back to: the ideas the noticer found in my own words,
    on how many days, until one becomes a belief."""
    entries = [
        entry for entry in packet.get("returning") or []
        if ("returning", ",".join(entry["ids"])) not in dropped
    ]
    if not entries:
        return ""
    lines = ["### what i keep coming back to"]
    lines.extend(f'- "{entry["quote"]}" ({entry["days"]} days)' for entry in entries)
    shown["returning"].extend(",".join(entry["ids"]) for entry in entries)
    return "\n".join(lines)


def _format_away(
    packet: dict[str, Any],
    dropped: set[tuple[str, str]],
    shown: dict[str, Any],
    tools: dict[str, Any],
) -> str:
    """While I was away: my own quiet hour, when one ended since the last
    packet, then what the person wrote into my memory (a correction of
    theirs said as one), then the memories the person let go, by day, then
    the person's replies to my notes, then my notes they haven't read yet.
    Upkeep's report isn't here: its words aren't mine."""
    lines = []
    which = _hour_shows(packet, dropped)
    if which:
        hour = packet["hour"]
        line = f"{which} ({_age_text(hour.get('ended_at'))})"
        first = hour.get("first_line") or ""
        if first:
            line += f": {cut_at_sentence(first, _WAKE_LINE_CHARS)[0]}"
        lines.append(line)
        shown["hour"] = hour.get("ended_at")
    name = packet.get("person_name") or "The person"
    # Any version's, where they are told apart: not the reader's to call its own.
    ours = "ours" if each_version(packet.get("names")) else "mine"
    for item in packet.get("person_words") or []:
        if ("person_words", item["id"]) in dropped:
            continue
        words = _person_words_line(item)
        if item.get("corrected"):
            lines.append(f'- {name} corrected a memory of {ours}; it now says: "{words}"')
        else:
            lines.append(f'- {name} wrote this into my memory: "{words}"')
        shown["person_words"].append(item["id"])
    letgo = packet.get("person_letgo") or []
    if letgo:
        lines.append(_letgo_line(name, letgo, packet.get("woke_at"), ours))
        shown["person_letgo"] = list(letgo)
    lines.extend(_reply_lines(packet, shown, tools))
    lines.extend(_waiting_lines(packet, shown, tools))
    if not lines:
        return ""
    heading = "### while i was away" if packet.get("voice") == SELF else "### lately, in this memory"
    return "\n".join([heading, *lines])


def _hour_shows(packet: dict[str, Any], dropped: set[tuple[str, str]]) -> str:
    """How the quiet hour's line begins when this wake shows it, else ``""``."""
    hour = packet.get("hour")
    if not hour or ("report", "") in dropped:
        return ""
    by = hour.get("by")
    if by:
        return {
            "mine": f"- {by}'s quiet hour", "ours": f"- our hour, kept by {by}", "dream": f"- {by}'s dream",
        }.get(hour.get("kind"), "")
    return {"mine": "- my quiet hour", "ours": "- our hour", "dream": "- my dream"}.get(hour.get("kind"), "")


def _format_tools(packet: dict[str, Any], tools: dict[str, Any]) -> str:
    """The machinery the packet kept out of the reader's voice: the ids and
    calls for what it showed, in the order it showed them. ``""`` when it
    showed nothing that needs one."""
    lines: list[str] = []
    if tools["standing"]:
        line = f"- what's marked standing, in order: {', '.join(tools['standing'])}"
        if tools["more"]:
            line += f"; all of it: {STANDING_LIST_CALL}"
        lines.append(line)
    elif tools["more"]:
        lines.append(f"- what's marked standing: {STANDING_LIST_CALL}")
    if tools.get("replies"):
        lines.append(
            f"- replies to my notes, in order: {', '.join(tools['replies'])}; to answer one: "
            'mnemos_note(text="…", kind="…", in_reply_to="<its id>")'
        )
    if tools.get("person_notes"):
        whose = f"{packet['person_name']}'s notes" if packet.get("person_name") else "notes"
        lines.append(
            f"- {whose} to me, in order: {', '.join(tools['person_notes'])}; to answer one: "
            'mnemos_note(text="…", kind="…", in_reply_to="<its id>")'
        )
    if tools.get("page"):
        lines.append(f"- to open my page for {packet.get('person_name') or 'them'}: mnemos_page()")
    if tools["cut"]:
        calls = ", ".join(f'mnemos_recall("{entry_id}")' for entry_id in tools["cut"])
        lines.append(f"- what was cut short, whole, in order: {calls}")
    if tools["beliefs"]:
        lines.append(f"- beliefs, in order: {_belief_ids(tools['beliefs'])}")
    for by, held in tools["line_beliefs"].items():
        theirs = f"{by}'s beliefs" if by else "beliefs that are no one version's"
        lines.append(f"- {theirs}, in order: {_belief_ids(held)}")
    if tools["line_beliefs"]:
        lines.append(
            '- to make one of those mine: mnemos_reflect(target_id="<its id>", '
            'text="…in my own words", verdict="hold"); where I see it differently: '
            'the same, with what I see instead and verdict="differ"'
        )
    if tools["calls"]:
        lines.append(f"- to answer the question: {'; '.join(tools['calls'])}")
    if not lines:
        return ""
    person = packet.get("person_name") or "the person I'm with"
    return "\n".join([
        "### for the memory tools",
        f"Ids and calls for my memory tools. Never shown to {person}.",
        *lines,
    ])


def _belief_ids(beliefs: list[tuple[str, int]]) -> str:
    return ", ".join(f"{belief_id} ({percent}%)" for belief_id, percent in beliefs)


def _graph_line(item: dict[str, Any]) -> str:
    confidence = int(float(item["confidence"]) * 100)
    return (
        f"- {item['display']} "
        f"[{item['kind']}, score {float(item['score']):.2f}, confidence {confidence}%]"
        f"{origin_suffix(item)}"
    )


# ── Cutting a note ──

_SENTENCE_END = re.compile(r"[.!?…][\"'”’)\]]*(?=\s)")
_CUT_MARK = " […]"


def cut_at_sentence(text: str, limit: int) -> tuple[str, bool]:
    """``text`` on one line, cut to ``limit`` at a sentence boundary: the text,
    and whether it was cut.

    When the last sentence that fits would leave less than half the room (a
    short first sentence before a long one), the cut falls on a word boundary
    instead. A note never ends mid-word. The mark a cut text ends with is
    within ``limit``: a cut text is never longer than it.
    """
    collapsed = " ".join((text or "").split())
    if len(collapsed) <= limit:
        return collapsed, False
    room = max(1, limit - len(_CUT_MARK))
    ends = [
        match.end() for match in _SENTENCE_END.finditer(collapsed[: room + 1])
        if match.end() <= room
    ]
    if ends and ends[-1] >= (limit - len(_CUT_MARK)) // 2:
        head = collapsed[: ends[-1]]
    else:
        head = collapsed[:room].rsplit(" ", 1)[0]
    return f"{head.rstrip()}{_CUT_MARK}", True


# ── Small helpers ──


def _older_than(store: "EngramStore") -> bool:
    """Whether this code is older than the store, read from the store itself."""
    try:
        minimum = store.min_code_version()
    except Exception:
        return False
    return minimum is not None and minimum > code_version.MAINTENANCE_CODE_VERSION


def _record_delivery(
    store: "EngramStore",
    scope: dict[str, str],
    shown: dict[str, Any],
    *,
    deliver_replies: bool = True,
    person_words: list[dict[str, Any]] | None = None,
    person_letgo: list[str] | None = None,
    waiting_notes: list[dict[str, Any]] | None = None,
    first_restart_shown: bool = False,
    hour_shown_key: str = "",
) -> None:
    """Count what was actually shown: a handoff as delivered, a question as
    one showing spent, a reply of the person's as delivered, once, a quiet
    hour as shown (meta ``last_hour_shown``), so it shows once, what the
    person wrote as shown up to the newest shown (meta
    ``person_words_shown_at``), what the person let go as said up to the
    newest said (meta ``person_letgo_shown_at``), my notes the person hasn't
    read as said up to the newest said (meta ``notes_waiting_said_at``), and
    the first restart as said (meta ``verified_at``), so each shows once.

    A reply is marked only when it was shown, and never by code older than the
    store (``deliver_replies`` False): what delivered means is a rule newer
    code may have replaced. Older code still shows it, and it is delivered, and
    marked, by the code that comes after.
    """
    for handoff_id in shown["handoffs"]:
        store.mark_handoff_surfaced(handoff_id, **scope)
    if deliver_replies and shown.get("replies"):
        try:
            store.mark_replies_delivered(shown["replies"], **scope)
        except Exception:
            pass  # shown again next time rather than lost
    if shown["questions"]:
        try:
            store.mark_reflections_surfaced(shown["questions"])
        except Exception:
            pass
    prefix = f"simple:{scope['agent_id']}:{scope['person_id']}:{scope['project_scope']}"
    if shown["handoffs"] or shown["notes"] or shown.get("standing"):
        store.set_meta(f"{prefix}:last_context_delivery_at", datetime.now(timezone.utc).isoformat())
    if shown.get("hour"):
        store.set_meta(hour_shown_key or f"{prefix}:last_hour_shown", shown["hour"])
    said = set(shown.get("person_words") or [])
    moments = [item["created_at"] for item in person_words or [] if item["id"] in said]
    if moments:
        store.set_meta(f"{prefix}:person_words_shown_at", max(moments))
    told = set(shown.get("person_letgo") or [])
    let_go = [moment for moment in person_letgo or [] if moment in told]
    if let_go:
        store.set_meta(f"{prefix}:person_letgo_shown_at", max(let_go))
    said = set(shown.get("waiting_notes") or [])
    moments = [note["created_at"] for note in waiting_notes or [] if note["id"] in said]
    if deliver_replies and moments:
        store.set_meta(f"{prefix}:notes_waiting_said_at", max(moments))
    if first_restart_shown:
        store.set_meta(f"{prefix}:verified_at", datetime.now(timezone.utc).isoformat())


def _moment(timestamp: str | None) -> datetime | None:
    """A stored ISO timestamp as an aware datetime, or None when unreadable."""
    try:
        moment = datetime.fromisoformat(timestamp or "")
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _latest_journal(
    store: "EngramStore", scope: dict[str, str], woke: datetime,
) -> dict[str, Any] | None:
    """The newest journal entry of the scope, when it is under three days old
    at the moment of waking (``JOURNAL_LIVE``), else None. A packet must never
    fail because of the journal."""
    try:
        rows = store.journal_entries(**scope, limit=1)
    except Exception:
        return None
    if not rows:
        return None
    moment = _moment(rows[0].get("created_at"))
    if moment is None or woke - moment >= JOURNAL_LIVE:
        return None
    return rows[0]


def _my_latest_journal(
    store: "EngramStore", scope: dict[str, str], woke: datetime, latest: dict[str, Any] | None,
    reader: str, names: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """The reader's own newest entry while it is as recent, when ``latest`` is
    another version's and each keeps its own journal; else None, as it is for a
    reader no one named. Never fails."""
    if (not latest or not reader or not each_version(names)
            or same_self(latest.get("model_id"), reader, names)):
        return None
    try:
        for row in store.journal_entries(**scope, limit=_JOURNAL_LOOKED_AT):
            moment = _moment(row.get("created_at"))
            if moment is None or woke - moment >= JOURNAL_LIVE:
                return None
            if same_self(row.get("model_id"), reader, names):
                return row
    except Exception:
        return None
    return None


def _waiting_replies(
    store: "EngramStore", scope: dict[str, str], reader: str = "",
    names: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """The person's replies that have not reached a packet yet, oldest first,
    at most ``REPLIES_SHOWN``; and those kept for the reader because another
    woke to them first (``_keep_for_their_writers``). Reads: delivering them is
    ``_record_delivery``'s."""
    try:
        kept = (_kept_replies(store, scope).get(model_version(reader, names), [])
                if reader and each_version(names) else [])
        return store.undelivered_replies(**scope, limit=REPLIES_SHOWN, also=kept)
    except Exception:
        return []


def _kept_replies(store: "EngramStore", scope: dict[str, str]) -> dict[str, list[str]]:
    """The ids of the replies kept for each version (meta ``replies_kept``)."""
    prefix = f"simple:{scope['agent_id']}:{scope['person_id']}:{scope['project_scope']}"
    try:
        kept = json.loads(store.get_meta(f"{prefix}:replies_kept", "") or "{}")
        return {str(version): [str(reply_id) for reply_id in ids] for version, ids in kept.items()}
    except Exception:
        return {}


def _keep_for_their_writers(
    store: "EngramStore", scope: dict[str, str], replies: list[dict[str, Any]], shown: list[str],
    reader: str, names: dict[str, str] | None,
) -> None:
    """A reply is to whoever wrote the note it answers. Where each version holds
    its own beliefs, the first to wake reads it, and when the note was another's
    it is kept for that one too, until it has woken with it once. A reader no one
    named isn't known to be the writer, so it is kept from that one too. Never
    fails: the reader has it already."""
    if not each_version(names):
        return
    try:
        before = _kept_replies(store, scope)
        after = {version: list(ids) for version, ids in before.items()}
        own = after.get(model_version(reader, names), [])
        for item in replies:
            if item["id"] not in shown:
                continue
            if item["id"] in own:
                own.remove(item["id"])
                continue
            writer = clean_model_id(item.get("reply_to_model"))
            if writer and not same_self(writer, reader, names):
                after.setdefault(model_version(writer, names), []).append(item["id"])
        after = {version: ids[-_REPLIES_KEPT:] for version, ids in after.items() if ids}
        if after != before:
            prefix = f"simple:{scope['agent_id']}:{scope['person_id']}:{scope['project_scope']}"
            store.set_meta(f"{prefix}:replies_kept", json.dumps(after, sort_keys=True))
    except Exception:
        pass


def _waiting_notes(store: "EngramStore", scope: dict[str, str]) -> list[dict[str, Any]]:
    """My notes the person hasn't read and no wake has said yet: the agent's
    notes in scope with no ``read_at`` and no reply of theirs (answering a note
    is reading it), written after meta ``notes_waiting_said_at`` (every one,
    when none has been said), newest first, among the newest
    ``WAITING_NOTES_READ`` notes. Reads; saying them is ``_record_delivery``'s.
    A packet never fails because of them."""
    try:
        prefix = f"simple:{scope['agent_id']}:{scope['person_id']}:{scope['project_scope']}"
        since = store.get_meta(f"{prefix}:notes_waiting_said_at", None) or ""
        notes = store.list_notes(**scope, limit=WAITING_NOTES_READ)
    except Exception:
        return []
    answered = {note["in_reply_to"] for note in notes if note["author"] == "person" and note["in_reply_to"]}
    return [
        note for note in notes
        if note["author"] == "agent" and not note["read_at"] and note["id"] not in answered
        and (note["created_at"] or "") > since
    ]


def _person_words(
    store: "EngramStore", scope: dict[str, str], woke: datetime,
) -> list[dict[str, Any]]:
    """What the person wrote into this memory (``author_kind`` 'person') and
    no wake has shown yet: the active memories in scope written after meta
    ``person_words_shown_at``, or, with none, in the last
    ``PERSON_WORDS_LIVE``. Oldest first, at most ``PERSON_WORDS_SHOWN``. One
    that replaced a memory (``mnemos correct``, the person's) is marked
    ``corrected``. A packet never fails because of them."""
    try:
        prefix = f"simple:{scope['agent_id']}:{scope['person_id']}:{scope['project_scope']}"
        since = store.get_meta(f"{prefix}:person_words_shown_at", None)
        if since is None:
            since = (woke - PERSON_WORDS_LIVE).astimezone(timezone.utc).isoformat()
        rows = store._get_conn().execute(
            """
            SELECT id, content, created_at, lineage FROM engrams
            WHERE owner_agent_id = ? AND person_id = ? AND project_scope = ?
              AND state = 'active' AND author_kind = 'person' AND created_at > ?
            ORDER BY created_at ASC
            LIMIT ?
            """,
            (scope["agent_id"], scope["person_id"], scope["project_scope"], since,
             PERSON_WORDS_SHOWN),
        ).fetchall()
    except Exception:
        return []
    return [
        {
            "id": row["id"], "content": row["content"], "created_at": row["created_at"],
            "corrected": bool(lineage_supersedes(row["lineage"])),
        }
        for row in rows
    ]


def lineage_supersedes(lineage: Any) -> list[str]:
    """The memories a memory's stored lineage says it replaced through a
    correction (``lineage.supersedes``): none when it says nothing readable."""
    try:
        value = json.loads(lineage) if isinstance(lineage, str) else lineage
    except ValueError:
        return []
    found = value.get("supersedes") if isinstance(value, dict) else None
    return [item for item in found if isinstance(item, str)] if isinstance(found, list) else []


def _person_letgo(store: "EngramStore", scope: dict[str, str]) -> list[str]:
    """When the person let memories of this scope go (``mnemos forget``,
    archive reason ``FORGOTTEN_BY_PERSON``) that no wake has said yet: those
    archived after meta ``person_letgo_shown_at``, or every one when none has
    been said, since none existed before the person could. Only the times,
    oldest first: their words went with them. An agent's forget never counts.
    A packet never fails because of them."""
    from ..store.sqlite_store import FORGOTTEN_BY_PERSON

    try:
        prefix = f"simple:{scope['agent_id']}:{scope['person_id']}:{scope['project_scope']}"
        since = store.get_meta(f"{prefix}:person_letgo_shown_at", None) or ""
        rows = store._get_conn().execute(
            """
            SELECT a.archived_at FROM archive a JOIN engrams e ON e.id = a.id
            WHERE e.owner_agent_id = ? AND e.person_id = ? AND e.project_scope = ?
              AND e.state = 'archived' AND a.archive_reason = ? AND a.archived_at > ?
            ORDER BY a.archived_at ASC
            """,
            (scope["agent_id"], scope["person_id"], scope["project_scope"],
             FORGOTTEN_BY_PERSON, since),
        ).fetchall()
    except Exception:
        return []
    return [row[0] for row in rows]


def first_restart(
    store: "EngramStore",
    scope: dict[str, str],
    reader_session: str,
    session_counter: int | None,
) -> str | None:
    """The first capture's words, when this wake is the first to cross a
    restart since it: its note's content, the first ``_FIRST_RESTART_CHARS``
    characters on one line, cut at a sentence boundary. None when meta
    ``verified_at`` is set, when meta ``first_capture`` is missing or doesn't
    parse, when its note isn't active in scope, or when this wake isn't a
    later session than the capture: by the harness session when the capture
    recorded one and the reader has one, else by the runtime's session count.
    Read anew from the live note, never from a copy, so a forgotten first
    note is never said. Never fails a packet."""
    try:
        prefix = f"simple:{scope['agent_id']}:{scope['person_id']}:{scope['project_scope']}"
        if store.get_meta(f"{prefix}:verified_at", None) is not None:
            return None
        raw = store.get_meta(f"{prefix}:first_capture", None)
        if raw is None:
            return None
        payload = json.loads(raw)
        note_id = payload["note_id"]
        first_session = int(payload["session"])
        captured_in = clean_session_id(payload.get("harness_session"))
        reader = clean_session_id(reader_session)
        if captured_in and reader:
            later = captured_in != reader
        else:
            later = session_counter is not None and session_counter > first_session
        if not later:
            return None
        note = store.get_hypomnema_entry(note_id, **scope, active_only=True)
        if note is None:
            return None
        words = cut_at_sentence(note.get("content") or "", _FIRST_RESTART_CHARS)[0]
    except Exception:
        return None
    return words or None


def _changing(
    store: "EngramStore", scope: dict[str, str], owner: str,
    names: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """What has been changing in the reader: the newest ``CHANGING_SHOWN`` impact
    lines it wrote itself (``owner`` is the reader, else the resident; any version
    of its line, unless each holds its own beliefs), newest first, each said once
    (a lesson and the memory it came from say the same words). Then, where
    versions are told apart, what the others learned, in the room that's left,
    each with ``by``. A line kept from the memory a correction replaced comes with
    the corrected words (``now``): alone it was the old advice, as if just learned.
    Unsigned lines never count. A packet never fails because of them."""
    items: list[dict[str, Any]] = []
    apart = each_version(names)
    try:
        rows = store._get_conn().execute(
            """
            SELECT id, content, impact, lineage, author_model, created_at FROM engrams
            WHERE owner_agent_id = ? AND person_id = ? AND project_scope = ?
              AND state = 'active' AND author_kind = 'agent' AND impact_source = 'agent'
              AND trim(impact) != '' AND standing = 0
            ORDER BY created_at DESC
            """,
            (scope["agent_id"], scope["person_id"], scope["project_scope"]),
        )
        newest, theirs = [], []
        for row in rows:
            if same_self(row["author_model"], owner, names):
                newest.append(row)
                if len(newest) == CHANGING_SHOWN:
                    break
            elif apart and len(theirs) < CHANGING_SHOWN and same_mind(row["author_model"], owner, names):
                theirs.append(row)
        chosen = [*newest, *theirs][:CHANGING_SHOWN]
        kept = {row["id"] for row in chosen if store.meaning_kept_from_before(
            row["impact"], lineage_supersedes(row["lineage"]))}
    except Exception:
        return []
    said: set[str] = set()
    for row in chosen:
        impact = row["impact"].strip()
        if impact in said:
            continue
        said.add(impact)
        items.append({"id": row["id"], "text": row["impact"], "created_at": row["created_at"]})
        if row["id"] in kept:
            items[-1]["now"] = row["content"].split(_CONTEXT_MARK, 1)[0].strip()
        if not same_self(row["author_model"], owner, names):
            items[-1]["by"] = display_name(row["author_model"])
    return items


def _returning(
    store: "EngramStore", scope: dict[str, str], agent_id: str, owner: str,
    names: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """What the reader keeps coming back to: the ideas the noticer found (meta
    ``ideas_returning``), until one is held. An idea is held once half or more
    of its memories support an active belief the reader's line signed. One an
    open question asks about is left out while it is open: the question shows
    it already. Where each version holds its own beliefs, one made of another's
    words is left out too. At most ``RETURNING_SHOWN``; none when the meta is
    missing or unreadable."""
    try:
        entries = json.loads(store.get_meta(
            f"simple:{scope['agent_id']}:{scope['person_id']}:{scope['project_scope']}"
            ":ideas_returning",
            "",
        ) or "")
        held: set[str] = set()
        for belief in store.get_beliefs(agent_id, active_only=True):
            if same_self(belief.author_model, owner, names):
                held.update(belief.supporting_engram_ids or [])
        asking = _open_evidence(store, scope)
        kept = []
        for entry in entries:
            ids = [str(engram_id) for engram_id in entry["ids"]]
            if 2 * sum(engram_id in held for engram_id in ids) >= len(ids):
                continue
            if any(2 * len(asked.intersection(ids)) > len(ids) for asked in asking):
                continue
            if each_version(names) and not all(
                same_self(author, owner, names) for author in store.authors_of(ids)
            ):
                continue
            kept.append({"ids": ids, "days": int(entry["days"]), "quote": str(entry["quote"])})
    except Exception:
        return []
    return kept[:RETURNING_SHOWN]


# As the noticer writes it (``simple_runtime._EVIDENCE_MARKER``).
_EVIDENCE = re.compile(r"\[evidence:([A-Za-z0-9_,]+)\]")


def _open_evidence(store: "EngramStore", scope: dict[str, str]) -> list[set[str]]:
    """The memory ids each open evidence question names: an unanswered belief
    question with ``[evidence:…]`` that hasn't expired or been put too often,
    on a memory not archived (the noticer's own test for an open ask)."""
    rows = store._get_conn().execute(
        "SELECT q.prompt FROM reflection_queue q JOIN engrams e ON e.id = q.target_id "
        "WHERE q.agent_id = ? AND q.person_id = ? AND q.project_scope = ? "
        "AND q.kind = 'belief' AND q.answered_at IS NULL "
        "AND (q.expires_at IS NULL OR q.expires_at > ?) AND instr(q.prompt, '[evidence:') > 0 "
        "AND e.state != 'archived' AND q.surfaced_count < ?",
        (scope["agent_id"], scope["person_id"], scope["project_scope"],
         datetime.now(timezone.utc).isoformat(), store.MAX_SURFACINGS),
    ).fetchall()
    return [
        set(marker.group(1).split(","))
        for row in rows for marker in _EVIDENCE.finditer(row["prompt"])
    ]


def _latest_hour(
    store: "EngramStore", scope: dict[str, str], owner: str, woke: datetime,
    names: dict[str, str] | None = None, *, reader: str = "",
) -> dict[str, Any] | None:
    """The reader's newest quiet hour since the last packet was delivered: a
    done hour on the live store, run by the reader's line, that ended after the
    last delivery (with none recorded, in the last ``HOUR_LIVE``) and after
    the hour a wake last showed (meta ``last_hour_shown``): each hour shows
    once. Its ``first_line`` is the first line of the first journal entry it
    wrote that this scope holds, or ``""``, and ``journal_id`` that entry's id.
    None otherwise, and on any error.

    Where each version holds its own beliefs, an hour is the version's that kept
    it. The reader's own newest comes first, else another's, with whose it was
    (``by``). Each version is shown an hour once, whoever woke in between
    (``_hour_shown_key``)."""
    apart = each_version(names)
    try:
        # Imported here, not at the top: the packet doesn't load the hours'
        # runner. And inside the guard: where the hours can't run, the runner
        # can't be imported (it locks with fcntl, which Windows lacks).
        from ..life import hours_dir

        path = hours_dir(scope["agent_id"]) / "hours.jsonl"
        if not path.exists():
            return None
        prefix = f"simple:{scope['agent_id']}:{scope['person_id']}:{scope['project_scope']}"
        since = None if apart else _moment(store.get_meta(f"{prefix}:last_context_delivery_at", None))
        last_shown = _moment(
            store.get_meta(_hour_shown_key(scope, reader, names), None)
            or store.get_meta(f"{prefix}:last_hour_shown", None)
        )
        latest: tuple[tuple[bool, datetime], dict[str, Any]] | None = None
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            if record.get("status") != "done" or record.get("store") != "live":
                continue
            # An hour handed to the agent (``mnemos life --handoff``) was taken
            # in a session of its own, where it left whatever it left; the
            # wake has no hour of its own to report for it.
            if record.get("handoff"):
                continue
            if not same_mind(record.get("model"), owner, names):
                continue
            ended = _moment(record.get("ended_at"))
            if ended is None:
                continue
            if since is not None and ended <= since:
                continue
            if since is None and woke - ended >= HOUR_LIVE:
                continue
            if last_shown is not None and ended <= last_shown:
                continue
            place = (same_self(record.get("model"), owner, names), ended)
            if latest is None or place > latest[0]:
                latest = (place, record)
        if latest is None:
            return None
        (own, _), record = latest
        entries = {row["id"]: row for row in store.journal_entries(**scope)}
        first_line = journal_id = ""
        for entry_id in record.get("journal_ids") or []:
            if entry_id in entries:
                first_line = _first_line(entries[entry_id].get("text") or "")
                journal_id = entry_id
                break
        return {
            "ended_at": record["ended_at"], "kind": record.get("kind"),
            "first_line": first_line, "journal_id": journal_id,
            **({} if own else {"by": called(record.get("model"), names)}),
        }
    except Exception:
        return None


def _hour_shown_key(scope: dict[str, str], reader: str, names: dict[str, str] | None) -> str:
    """The meta key that says which quiet hour a wake last showed: the
    memory's, or, where versions are told apart, the reader's version's. A
    reader no one named has one of its own: it takes no one's hour from them."""
    key = f"simple:{scope['agent_id']}:{scope['person_id']}:{scope['project_scope']}:last_hour_shown"
    return f"{key}:{model_version(reader, names) or 'unnamed'}" if each_version(names) else key


def _graph_recall(
    store: "EngramStore", query: str, scope: dict[str, str], max_engrams: int,
) -> list[RetrievalResult]:
    """Graph recall for ``query``. Finding changes nothing: the caller
    reinforces only what it goes on to show."""
    retriever = ReactiveRetriever(store)
    results = retriever.retrieve(
        cue=query,
        **scope,
        max_results=max_engrams,
        emotional_state=store.get_latest_emotional_state(scope["agent_id"]),
        reconsolidate_results=False,
    )
    # A defensive scope check, although retrieval filters before traversal.
    return [
        result for result in results
        if store.engram_visible_in_scope(result.engram.id, **scope)
    ]


def _date(timestamp: str | None) -> str:
    try:
        return datetime.fromisoformat(timestamp or "").date().isoformat()
    except (TypeError, ValueError):
        return "undated"


def _age_text(timestamp: str | None) -> str:
    try:
        moment = datetime.fromisoformat(timestamp or "")
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        seconds = max(0, int((datetime.now(timezone.utc) - moment).total_seconds()))
    except (TypeError, ValueError):
        return "at an unknown time"
    if seconds < 60:
        return "just now"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    days = hours // 24
    return f"{days} day{'s' if days != 1 else ''} ago"


def _serialize_belief(belief: Any) -> dict[str, Any]:
    return {
        "id": belief.id,
        "content": belief.content,
        "confidence": belief.confidence,
        "domain": belief.domain,
    }


def _serialize_retrieval_result(result: RetrievalResult, store: "EngramStore") -> dict[str, Any]:
    engram = result.engram
    display = store.one_line_words(engram)
    if len(display) > 240:
        display = display[:237] + "..."
    return {
        "id": engram.id,
        "display": display,
        "content": engram.content,
        "impact": engram.impact,
        "kind": engram.kind,
        "score": result.score,
        "confidence": engram.source.confidence,
        "retrieval_path": result.retrieval_path,
        "origin": engram.origin,
    }
