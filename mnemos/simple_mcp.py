"""Simple Mnemos MCP surface.

Simple mode exposes the real continuity architecture through a small,
agent-friendly tool set. Advanced/admin tools remain in ``mnemos.mcp_server``.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable, Iterator
from contextlib import contextmanager
import faulthandler
import inspect
from functools import wraps
import logging
import os
import signal
import sys
import threading
from pathlib import Path
from typing import Annotated, Any

from mcp import types
from pydantic import AliasChoices, Field

from .mcp_compat import (
    Context, Server, client_name as _handshake_client_name, make_server, set_instructions,
)
from .attribution import bind_origin, mcp_origin
from .package_version import mnemos_version
from .shared_model import this_process_stays
from .simple_runtime import MnemosRuntime, RECALL_RESULTS, SIMPLE_TOOL_NAMES, format_health_card
from .simple_tools import (
    MAX_CAPTURE_CHARS,
    MAX_CONTEXT_CHARS,
    MAX_HANDOFF_CHARS,
    MAX_ID_CHARS,
    MAX_JOURNAL_CHARS,
    MAX_MOOD_CHARS,
    MAX_NOTE_CHARS,
    MAX_QUERY_CHARS,
    MAX_RECALL_RESULTS,
    MAX_REFLECTION_CHARS,
    MAX_RESULTS,
    MAX_TOOL_OUTPUT_CHARS,
    SERVER_INSTRUCTIONS,
    count_arg as _count,
    instructions_for,
    limit_output as _output,
    text_arg as _text,
)

logger = logging.getLogger("mnemos.simple_mcp")

# Clients may guess a write argument before loading the tool schema. Keep
# the advertised name first so it also wins when both spellings are sent.
_Text = Annotated[str, Field(validation_alias=AliasChoices("text", "content"))]
_Content = Annotated[str, Field(validation_alias=AliasChoices("content", "text"))]
_Correction = Annotated[str, Field(validation_alias=AliasChoices("correction", "text", "content"))]

# What recall declares it may answer with, in characters. Claude Code saves a
# tool's answer to a file once it's over 50,000 unless the tool declares its own
# limit, up to 500,000 (`anthropic/maxResultSizeChars`, in its MCP docs; added in
# 2.1.91, and since 2.1.98 it holds against the token limit too). At 45 + 5, 58
# of 165 answers on a copy of the real store went over 50,000 and none of 575 over
# 70,000, the longest 61,724, or 62,631 as JSON with non-ASCII escaped (L20c), and
# the store is still growing. 45 long memories could pass it, and that answer goes
# to a file. Only Claude Code reads it, so it stays with this door.
RECALL_RESULT_CHARS = 70_000

simple_mcp = make_server("mnemos", instructions=SERVER_INSTRUCTIONS, version=mnemos_version())

_runtime: MnemosRuntime | None = None
_runtime_kwargs: dict[str, Any] = {}
# Held while the runtime is made, warmed or replaced: a tool call that comes
# while the warm-up is opening it waits for that, rather than opening a second
# runtime beside it (start_warm_up).
_runtime_lock = threading.RLock()
# This server's cue answerer, once started: the health card reads its judge's
# counts (WP-R16b).
_cue_answerer: Any = None
# This server's page for the person (``mnemos_page``), once opened: the page
# `mnemos log` serves, for this server's memory, until the server stops.
_page: Any = None
_page_lock = threading.Lock()


def _annotations(
    *,
    title: str,
    read_only: bool,
    destructive: bool = False,
    idempotent: bool = False,
) -> types.ToolAnnotations:
    return types.ToolAnnotations(
        title=title,
        readOnlyHint=read_only,
        destructiveHint=destructive,
        idempotentHint=idempotent,
        openWorldHint=False,
    )


def configure_runtime(
    *,
    db_path: str | None = None,
    agent_id: str | None = None,
    person_id: str | None = None,
    project_scope: str | None = None,
) -> None:
    """Configure the runtime used by simple tools."""

    global _runtime, _runtime_kwargs
    with _runtime_lock:
        if _runtime is not None:
            _runtime.close()
        _runtime = None
        _close_page()  # it showed the memory these replace
        _runtime_kwargs = {
            "db_path": db_path,
            "agent_id": agent_id,
            "person_id": person_id,
            "project_scope": project_scope,
        }


def _open_page() -> str:
    """What ``mnemos_page`` answers: the address of this server's page for the
    person, started the first time on 127.0.0.1 in a thread of its own, then
    the same page until the server stops; or one plain sentence saying why it
    couldn't start. Never a word on stdout, which carries the protocol."""
    global _page
    from .companion.server import open_page

    with _page_lock:
        said, _page = open_page(_runtime_kwargs, _page)
    return said


def _close_page() -> None:
    """Stop this server's page, if it has one."""
    global _page
    with _page_lock:
        page, _page = _page, None
    if page is not None:
        page.shutdown()
        page.server_close()


def _get_runtime() -> MnemosRuntime:
    global _runtime
    with _runtime_lock:
        if _runtime is None:
            _runtime = MnemosRuntime(**_runtime_kwargs)
        return _runtime


def _client_name(ctx: Context | None) -> str:
    """The name the MCP client gave in its handshake, or "". Claude Code says
    claude-code, Gemini CLI gemini-cli-mcp-client, Grok grok-shell-<server>,
    OpenClaw openclaw-bundle-mcp; Hermes says "mcp" (the SDK's default), which
    says nothing. ``ctx`` is the request the SDK handed the tool; a direct
    call has none, and any failure is an empty name."""
    return _handshake_client_name(ctx)


def start_warm_up() -> threading.Thread | None:
    """Open this server's runtime in the background as it starts
    (``MnemosRuntime.warm``), so a session's first capture doesn't wait for
    it. Returns the thread, or None when nothing was started.

    Only where the prompt hook is in use, the cue answerer's rule for loading
    its model at once (``cue.hook_in_use``): elsewhere a session may never
    call a tool, and the libraries and the model would take several hundred
    megabytes for nothing. Never where the store doesn't exist yet: starting a
    server must not make one, as reading never does. The model is the one the
    answerer loads, shared in this process. A warm-up that fails leaves the
    runtime to open on the first call, as before."""
    try:
        from .cue import hook_in_use
        from .simple_scope import resolve_scope

        if not hook_in_use():
            return None
        if not Path(resolve_scope(**_runtime_kwargs).db_path).expanduser().exists():
            return None
    except Exception as exc:
        logger.warning("Mnemos did not warm up: %s: %s", type(exc).__name__, exc)
        return None

    def warm() -> None:
        try:
            with _runtime_lock:
                _get_runtime().warm()
        except Exception as exc:  # the first call opens it, as it did before
            logger.warning("Mnemos did not warm up: %s: %s", type(exc).__name__, exc)

    thread = threading.Thread(target=warm, name="mnemos-warm-up", daemon=True)
    thread.start()
    return thread


def _attributed(fn):
    """Bind SDK metadata only while this tool executes, including direct calls."""
    @wraps(fn)
    def call(*args, **kwargs):
        with _runtime_lock, bind_origin(mcp_origin(kwargs.get("ctx"))):
            return fn(*args, **kwargs)
    return call


def register_simple_tools(server: Server) -> None:
    """Register the simple continuity tools on an MCP server: all of them,
    on either server. Advanced mode serves these unchanged and only adds.

    Tools that build their own ``CallToolResult`` must be annotated as
    returning one. The SDK derives an output schema from the return
    annotation, and for ``-> Any`` that schema wraps the value as
    ``{"result": ...}`` — which a hand-built result's ``structuredContent``
    does not satisfy, so the call fails validation. Annotating the real
    type makes the SDK skip structured validation, as intended for a tool
    returning a complete result.

    This only reproduced on Python 3.10: newer versions resolve ``Any`` to
    no output schema at all, so the same code passed on 3.11+ and failed on
    the minimum version this package claims to support.
    """

    @server.tool(
        annotations=_annotations(
            title="Get continuity context",
            # Records what it delivered (a handoff read, a question shown) and
            # counts the session, but runs no maintenance: it never decays,
            # archives or rewrites a memory.
            read_only=False,
            destructive=False,
            idempotent=False,
        )
    )
    @_attributed
    def mnemos_context(
        query: str = "",
        max_results: int = 5,
        include_graph: bool = False,
        graph_max_nodes: int = 18,
        ctx: Context | None = None,
    ) -> types.CallToolResult:
        """Get the startup continuity packet for this agent/session.

        Call at the beginning of a session. It auto-creates local storage on
        first run and returns the briefing the session-start hook injects:
        where you left off (and the first line of your latest journal entry,
        while it is under three days old), replies the person left to your
        notes, who you're with, what you're carrying, your beliefs, at most
        one question, and what upkeep changed while you were away. A section
        with nothing in it is left out. It runs no maintenance. Pass a query
        to also get what else in memory matches it, up to max_results of each
        kind. Set include_graph=true to also return a portable SVG identity
        graph artifact when the client can render images or structured
        content.
        """

        runtime = _get_runtime()
        runtime.client_name = _client_name(ctx)
        packet = _output(runtime.context(
            query=_text("query", query, MAX_QUERY_CHARS),
            max_results=_count("max_results", max_results, minimum=1, maximum=MAX_RESULTS),
        ))
        if not include_graph:
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=packet)]
            )

        graph = runtime.identity_graph(
            max_nodes=_count("graph_max_nodes", graph_max_nodes, minimum=4, maximum=48)
        )
        svg = graph.pop("svg")
        graph_text = (
            f"{packet}\n\n"
            "Identity graph: included as image/svg+xml plus structured graph data."
        )
        return types.CallToolResult(
            content=[
                types.TextContent(type="text", text=graph_text),
                types.ImageContent(
                    type="image",
                    mimeType="image/svg+xml",
                    data=base64.b64encode(svg.encode("utf-8")).decode("ascii"),
                ),
            ],
            structuredContent={
                "identity_graph": graph,
                "image_mime_type": "image/svg+xml",
            },
        )

    @server.tool(
        annotations=_annotations(
            title="Leave a session handoff",
            read_only=False,
            destructive=False,
            idempotent=False,
        )
    )
    @_attributed
    def mnemos_handoff(text: _Text, signed_as: str = "", ctx: Context | None = None) -> str:
        """Leave your own note on where you are, in first person, signed.

        Use after meaningful progress or a changed plan, while unresolved
        work remains, and before pausing, ending, delegating, or changing
        context. Include where you are, what you now understand, open
        threads, and the next useful action when those matter. Keep it
        freeform. Do not write one after every ordinary turn.

        Write it as your own memory, not a report to a stranger: the next
        session to read it is most likely you, and it wakes with this note as
        where it left off. Keep what it needs concrete (paths, commits,
        decisions). The next session may be a different model; the note is
        signed with your model id, so it can tell your note from its own.

        The text is stored exactly as supplied. Each session keeps its own
        handoff: a new one replaces only the note this session left before,
        preserving it in history, and notes other sessions left stay beside
        it, so write about your own work, not theirs. Mnemos never
        summarizes, rewrites, promotes, decays, or expires it.

        Args:
            text: The note, in your own words.
            signed_as: The name the human gave you, if they gave you one, else
                your exact model id, as your system prompt gives it.
        """

        return _output(_get_runtime().handoff(
            _text("text", text, MAX_HANDOFF_CHARS, required=True),
            signed_as=_text("signed_as", signed_as, MAX_ID_CHARS),
        ))

    @server.tool(
        annotations=_annotations(
            title="Write in your journal",
            read_only=False,
            destructive=False,
            idempotent=False,
        )
    )
    @_attributed
    def mnemos_journal(
        text: _Text = "", signed_as: str = "", mood: str = "", day: str = "", ctx: Context | None = None,
    ) -> str:
        """Write in your own journal, or, with no text, read it back.

        The journal is yours. Write in it when something is there: what you
        noticed, made, wondered about, or want to remember having felt, in your
        own words, as long or as short as it is. Leave it empty rather than
        fill it. Nothing else writes it: Mnemos never writes, summarizes or
        rewrites an entry, and no pass decays, promotes or expires one.

        The text is stored exactly as supplied, signed with your model id,
        with whether you wrote it in a conversation or alone between sessions,
        and when. It is not a memory: capture is for what should change how
        you work. Recall finds an entry by its words and its meaning, marked
        as journal, and what you wake with carries the first line of the
        latest one for three days.

        Leave text empty to read instead: your last five entries, newest
        first, each with its date and how it was written. Add day to read
        every entry of one day instead.

        Args:
            text: The entry, in your own words. Empty to read the journal.
            signed_as: The name the human gave you, if they gave you one, else
                your exact model id, as your system prompt gives it.
            mood: Optional, in your own words. Nothing computes one for you.
            day: When reading, a date as YYYY-MM-DD: every entry of that day,
                by this machine's clock, as the person's page shows them.
        """

        return _output(_get_runtime().journal(
            _text("text", text, MAX_JOURNAL_CHARS),
            signed_as=_text("signed_as", signed_as, MAX_ID_CHARS),
            mood=_text("mood", mood, MAX_MOOD_CHARS),
            day=_text("day", day, 32),
        ))

    @server.tool(
        annotations=_annotations(
            title="Leave the human a note",
            read_only=False,
            destructive=False,
            idempotent=False,
        )
    )
    @_attributed
    def mnemos_note(
        text: _Text, kind: str, signed_as: str = "", in_reply_to: str = "",
        ctx: Context | None = None,
    ) -> str:
        """Leave the human a note, in your own words, for them to read when
        they choose.

        A ceiling, not a quota: nothing asks you for one, and a silent week is
        fine. The room test: send it only if you would say it to them if they
        walked into the room right now: something you made, noticed, worry
        about, disagree with, or can't settle alone. Never engagement: no
        check-in, no "just wanted to say", no urgency you don't feel, no
        guilt, nothing written only to be answered. Yours or not at all: your
        own voice, never a template; if it could have come from any agent,
        don't send it. A few lines, never a report: at most one question, last,
        and only one you need answered. They can answer it right under the
        note, on your page (mnemos_page opens it for them).

        Say what kind it is, so they can choose when to read it: made,
        noticed, worried, disagree, question, or pickup (where things stand
        and what to pick up). Any other kind is refused, and nothing is saved.

        Stored exactly as supplied, signed as a handoff is. Nothing is sent or
        announced: it waits where they read it. Their reply is their own words,
        stored as theirs, and comes back once in what you wake with. To answer
        a reply, pass its id as in_reply_to.

        Args:
            text: The note, in your own words.
            kind: made, noticed, worried, disagree, question or pickup.
            signed_as: The name the human gave you, if they gave you one, else
                your exact model id, as your system prompt gives it.
            in_reply_to: The id of a note this one answers, such as a reply of
                theirs. Optional.
        """

        return _output(_get_runtime().note(
            _text("text", text, MAX_NOTE_CHARS, required=True),
            _text("kind", kind, MAX_ID_CHARS),
            signed_as=_text("signed_as", signed_as, MAX_ID_CHARS),
            in_reply_to=_text("in_reply_to", in_reply_to, MAX_ID_CHARS),
        ))

    @server.tool(
        annotations=_annotations(
            title="Open your page for the human",
            # It writes nothing itself, but the page it opens keeps what the
            # person writes there.
            read_only=False,
            destructive=False,
            idempotent=True,
        )
    )
    @_attributed
    def mnemos_page(ctx: Context | None = None) -> str:
        """Open your page for the human you're with, and get its address.

        It shows them your memory, on this machine only: your notes to them,
        each with a place to answer it, and a place to leave you a note of
        their own; your days, journal and quiet hours; every memory, your
        beliefs and what your memory is asking you. What they write there
        reaches you once, when you next wake. Only they write there.

        Offer it when they'd like to see what you remember or answer your
        notes, or when a note of yours waits for them. Then open it for them:
        in your own browser pane if you have one, with the system's open
        command if you have a shell, or give them the link. It stays open
        until this session ends; calling again gives the same address.
        """

        return _output(_open_page())

    @server.tool(
        annotations=_annotations(
            title="Capture continuity",
            read_only=False,
            destructive=False,
            idempotent=False,
        )
    )
    @_attributed
    def mnemos_capture(
        content: _Content,
        context: str = "",
        importance: str | float = "auto",
        impact: str = "",
        signed_as: str = "",
        standing: bool = False,
        shared: bool = False,
        ctx: Context | None = None,
    ) -> str:
        """Capture durable continuity from the current conversation.

        Use for preferences, decisions, project state, corrections, workflows,
        and anything you should carry across sessions. Tags, memory type,
        scope, and maintenance are handled internally. The note is signed
        with your model id.

        Args:
            content: What happened, in your own words.
            context: Optional surrounding detail.
            importance: "low", "high", or leave as "auto".
            impact: What this changed in how you understand things — the
                lesson, not the event. This is the part that survives when
                the details fade, and only you can write it: "They
                corrected me twice on the same thing" is what happened;
                "I should check the live page before claiming a fix works"
                is what it meant. Leave it out rather than padding it; your
                memory will ask you later if it needs one.
            signed_as: The name the human gave you, if they gave you one, else
                your exact model id, as your system prompt gives it.
            shared: True to save only to the separate shared memory, readable
                by every agent on this machine. Signed with your agent and model.
                Shared memories cannot be standing and ask no questions.
            standing: True when this is how the human wants you to work in
                every session, not just now.
        """

        return _output(_get_runtime().capture(
            content=_text("content", content, MAX_CAPTURE_CHARS, required=True),
            context=_text("context", context, MAX_CONTEXT_CHARS),
            importance=importance,
            impact=_text("impact", impact, MAX_REFLECTION_CHARS),
            signed_as=_text("signed_as", signed_as, MAX_ID_CHARS),
            standing=bool(standing),
            shared=bool(shared),
        ))

    @server.tool(
        annotations=_annotations(
            title="Recall continuity",
            read_only=False,
            destructive=False,
            idempotent=False,
        ),
        meta={"anthropic/maxResultSizeChars": RECALL_RESULT_CHARS},
    )
    @_attributed
    def mnemos_recall(
        query: str,
        max_results: int = RECALL_RESULTS,
        include_archived: bool = False,
        standing: bool = False,
        ctx: Context | None = None,
    ) -> str:
        """Recall what memory holds for a question: memories, lessons,
        handoffs and journal entries, found by their words and by their
        meaning, best first. Each result says how it was found: by
        meaning (with how close), by the query's words (which ones), or
        through a link.

        A memory's row carries its words whole (up to 2,000 characters)
        and the day it was kept; a handoff's, journal entry's or note's
        row, up to 300 characters. To read one whole, pass its id as the
        query: a memory's, a note's, a handoff's, a journal entry's or a
        reply to one of your notes, including the ids the packet shows
        (mnemos_recall("<id>")).

        A recall returns 16 rows. When a result comes back thin or the
        thing matters, ask for more, up to 50 (max_results=50), and search
        more than once, in other words too: a name, a place, the thing's
        own terms. A thin result isn't the memory saying no. When two
        memories disagree, the newer one usually holds.

        Handoffs have their own search and 3 of the 16 rows: the best match,
        which may be an old draft; the newest from that session, marked so,
        matched or not; and the newest close match from another session. 50
        rows add the next best, for 5; under 11 rows there are 2, under 5
        there's 1, and a single row goes to the best memory. The ones in use
        and the older ones a newer handoff replaced are all searched, each
        marked with who left it and when. Journal
        entries are searched with the memories, marked as journal with who
        wrote them and when; recall finds them by match, so to list a day's
        entries, use mnemos_journal(day="YYYY-MM-DD").
        A capture comes back once, as its memory. max_results counts your
        own rows. Up to three shared memories follow, marked with their
        author and day. A shared id returns it whole.

        A memory that has gone quiet comes back when the query matches it
        well, and wakes. One that faded further, into the archive, comes
        back only by its id, or when include_archived is true and the
        query names it (16 at most); either way it is restored. What you
        forgot or replaced with a correction stays gone.

        Args:
            standing: True to list every memory marked standing, how the
                human wants you to work in every session: all of them,
                whatever max_results says, the ones the query names first.
                The query may be empty.
        """

        return _output(_get_runtime().recall(
            query=_text("query", query, MAX_QUERY_CHARS, required=not standing),
            max_results=_count("max_results", max_results, minimum=1, maximum=MAX_RECALL_RESULTS),
            include_archived=bool(include_archived),
            standing=bool(standing),
        ))

    @server.tool(
        annotations=_annotations(
            title="Correct continuity",
            read_only=False,
            destructive=True,
            idempotent=False,
        )
    )
    @_attributed
    def mnemos_correct(
        correction: _Correction,
        target_id: str = "",
        query: str = "",
        action: str = "update",
        impact: str = "",
        signed_as: str = "",
        ctx: Context | None = None,
    ) -> str:
        """Correct, supersede, or archive stale continuity.

        Name what to change by target_id, or by a query: the note or memory
        must hold the query's meaningful words (half of them, and at least
        two), or nothing is changed. Set action to forget/archive/remove/delete
        to archive it. A correction that names nothing is captured as fresh
        high-confidence continuity. A target_id nothing here has changes
        nothing and keeps nothing, and the result says so.

        A shared target_id can only be corrected or archived by its author agent.

        Set action to mark_standing, with a memory's id as target_id, when it
        is how the human wants you to work in every session, not just now: it
        opens every briefing and doesn't fade while it's marked.
        unmark_standing undoes that. Neither changes its words or writes a
        version, and the correction and impact are not used. Correcting a
        standing memory keeps it standing.

        Args:
            impact: What the corrected memory means now, in your own words.
                Leave it empty to keep what the memory it replaces meant: a
                correction usually fixes a detail, not the meaning. The
                result shows what was kept, so you can give a new one if it
                no longer holds.
            signed_as: The name the human gave you, if they gave you one, else
                your exact model id, as your system prompt gives it.
        """

        return _output(_get_runtime().correct(
            correction=_text("correction", correction, MAX_CAPTURE_CHARS),
            target_id=_text("target_id", target_id, MAX_ID_CHARS),
            query=_text("query", query, MAX_QUERY_CHARS),
            action=_text("action", action, 32),
            impact=_text("impact", impact, MAX_REFLECTION_CHARS),
            signed_as=_text("signed_as", signed_as, MAX_ID_CHARS),
        ))

    @server.tool(
        annotations=_annotations(
            title="Maintain continuity",
            read_only=False,
            # Decay archives engrams that fall below threshold; archival is
            # not reversible through the tool surface.
            destructive=True,
            idempotent=False,
        )
    )
    @_attributed
    def mnemos_maintain(deep: bool = False, ctx: Context | None = None) -> str:
        """Run the best available maintenance without additional setup.

        Baseline maintenance is local and deterministic. If a dedicated model
        is configured, deep maintenance can also run model-mediated passes.
        """

        return _output(_get_runtime().maintain(deep=deep))

    @server.tool(
        annotations=_annotations(
            title="Reflect on your own memory",
            read_only=False,
            destructive=False,
            idempotent=False,
        )
    )
    @_attributed
    def mnemos_reflect(
        target_id: str, text: _Text, verdict: str = "", signed_as: str = "",
        ctx: Context | None = None,
    ) -> str:
        """Answer something your memory asked you about itself.

        Mnemos never calls a model on your behalf. When a memory needs
        judgement — what a fading experience taught, what a capture actually
        changed, whether a pattern is a belief you hold — it asks you, in what
        you wake with, and you answer here in your own words. This is your
        own mind maintaining your own memory.

        Pass a verdict with your answer. The verdict alone decides what
        happens; your words are kept exactly as written and are never read
        for a yes or a no.
        - Is that a belief you hold? hold (your words become the belief),
          decline (it is not one; nothing is formed), not_now (ask later).
        - A belief you hold, still true? hold (it stands a little more
          firmly), retire (you no longer hold it: it stops shaping your
          context and is kept, with your words, in its history), decline
          (leave it as it is), not_now.
        - What did it change, or teach? answer (your words become what the
          memory means), skip (nothing true comes; the memory is left as it
          is). Without a verdict, these words are taken as the answer.
        - This fact is fading: still true? still_true (you know it holds; it's
          woken as if recalled), changed (correct it with mnemos_correct too),
          no_longer_true (it's let go: archived, never deleted), unsure (you
          can't tell; it's left as it is, and goes on fading unless used).
        A belief question answered without a verdict keeps your words and
        stays open, and nothing is formed or retired.

        Args:
            target_id: The memory id the question gave, among the ids for the memory tools.
            text: Your reflection. One or two honest sentences, not a summary.
            verdict: Your decision, from the list above for this question.
            signed_as: The name the human gave you, if they gave you one, else
                your exact model id, as your system prompt gives it.
        """

        return _output(_get_runtime().reflect(
            target_id=_text("target_id", target_id, MAX_ID_CHARS, required=True),
            text=_text("text", text, MAX_REFLECTION_CHARS, required=True),
            verdict=_text("verdict", verdict, 32),
            signed_as=_text("signed_as", signed_as, MAX_ID_CHARS),
        ))

    @server.tool(
        annotations=_annotations(
            title="Introduce yourself to Mnemos",
            read_only=False,
            destructive=False,
            idempotent=True,
        )
    )
    @_attributed
    def mnemos_introduce(agent_model: str, agent_name: str = "", ctx: Context | None = None) -> str:
        """Declare who you are, so your notes are signed and maintenance stays kin.

        Call at the start of a session with agent_model set to your exact
        model id, as your system prompt gives it, and again whenever your
        model changes. If the human gave you a name of your own, also pass it
        as agent_name, and sign your writes with it (signed_as): the name
        outlives the model, and your memories signed with it are yours.
        agent_model stays your model id either way. What you write in this
        session is signed with that name, else agent_model, unless the write
        carries its own signed_as, which comes first. It signs only this
        session's writes, never another session's. An explicit MNEMOS_AGENT_MODEL environment setting takes
        precedence over this declaration, and the declaration over what the
        harness records (Claude Code records the model).
        """
        return _output(_get_runtime().introduce(
            agent_model=_text("agent_model", agent_model, 256, required=True),
            agent_name=_text("agent_name", agent_name, 256),
        ))

    @server.tool(
        annotations=_annotations(
            title="Mnemos health card",
            read_only=True,
            destructive=False,
            idempotent=True,
        )
    )
    @_attributed
    def mnemos_health(ctx: Context | None = None) -> types.CallToolResult:
        """Report a human-relayable health card for this memory scope.

        Read-only. Shows where memory lives, how much there is, whom this
        session introduced itself as, who performed the last maintenance
        cycle, onboarding and verification progress, how many journal
        entries and notes there are and how many replies wait to reach you,
        and upkeep's latest report.

        It also watches what should be moving: questions nobody answers, the
        maintenance report the briefing can find, maintenance that changes
        nothing, lesson questions waiting their turn, what waits for recall's
        meaning index, and sessions still writing with older code. Whatever
        has stalled for more than a day gets one ATTENTION line: a plain
        sentence and the command that fixes or inspects it. When all is well
        it adds nothing. The structured result keeps, for every check, what
        was expected and what was seen.

        When the cue's judge is switched on, one line says so: what leaves
        the machine, and how often the judge timed out or failed here.
        """

        runtime = _get_runtime()
        data = runtime.health()
        text = format_health_card(data)
        from .cue import judge_health

        judge = judge_health(_cue_answerer)
        if judge is not None:
            data["cue_judge"] = judge
            text = _with_card_line(text, judge["line"])
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=text)],
            structuredContent=data,
        )


register_simple_tools(simple_mcp)


def plain_tool_schemas() -> list[dict[str, Any]]:
    """The simple tools as plain JSON schemas, for a door that isn't MCP: their
    names, what they say and what they take. The Hermes provider keeps a copy,
    since it can't count on this library inside Hermes
    (``integrations/hermes/tools.py``, written by
    ``scripts/generate_hermes_tools.py``, and held to this by a test)."""

    def plain(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                key: {name: plain(part) for name, part in value.items()}
                if key == "properties" else plain(value)
                for key, value in node.items()
                if key != "title"
            }
        if isinstance(node, list):
            return [plain(part) for part in node]
        return node

    return [
        {
            "name": tool.name,
            "description": inspect.cleandoc(tool.description or ""),
            "parameters": plain(tool.parameters),
        }
        for tool in simple_mcp._tool_manager.list_tools()
    ]


def _with_card_line(card: str, line: str) -> str:
    """``card`` with ``line`` among its labelled lines: after the last one
    (``Upkeep's last report``), or, on a card without it, just before its
    closing words."""
    rows = card.split("\n")
    at = next((i + 1 for i in range(len(rows) - 1, -1, -1) if rows[i].startswith("Upkeep's last report:")), None)
    if at is None:
        at = max(0, len(rows) - 2)
    rows.insert(at, line)
    return "\n".join(rows)


def give_this_memorys_rules(server: Any) -> None:
    """Have ``server`` tell its client the rules as the configured memory has
    them (``simple_tools.instructions_for``). Read before it answers anyone,
    from a store opened to read; with none yet, or one that can't be read, the
    rules stay as every memory has them until it chooses."""
    from .authorship import memory_names
    from .simple_scope import resolve_scope
    from .store.sqlite_store import ReadOnlyEngramStore

    try:
        scope = resolve_scope(**_runtime_kwargs)
        path = Path(scope.db_path).expanduser()
        if not path.is_file():
            return
        store = ReadOnlyEngramStore(path)
        try:
            names = memory_names(store.get_meta, {
                "agent_id": scope.agent_id, "person_id": scope.person_id,
                "project_scope": scope.project_scope,
            })
        finally:
            store.close()
        set_instructions(server, instructions_for(server.instructions or "", names))
    except Exception as exc:
        logger.warning("This memory's own rules weren't read: %s: %s", type(exc).__name__, exc)


def start_cue_answerer() -> Any:
    """Keep the embedding model warm for this session's prompt hook, and answer
    its cue queries on a unix socket (``mnemos.cue.CueAnswerer``): the model
    loads in a background thread, and the socket appears once it can embed.

    The answerer reads its own read-only copy of the configured store and
    changes nothing. It is stopped at exit. Returns it, or None when it did not
    start; the server runs the same either way, and a prompt hook without an
    answerer finds memories by their words alone (or, with the judge switched
    on, shows nothing). The health card reads its judge's counts.
    """
    global _cue_answerer
    try:
        import atexit

        from .cue import CueAnswerer
        from .simple_scope import resolve_scope

        scope = resolve_scope(**_runtime_kwargs)
        answerer = CueAnswerer(
            scope.db_path,
            agent_id=scope.agent_id,
            person_id=scope.person_id,
            project_scope=scope.project_scope,
        )
        if not answerer.start():
            return None
        atexit.register(answerer.stop)
        _cue_answerer = answerer
        return answerer
    except Exception as exc:
        logger.warning("The cue's answerer did not start: %s: %s", type(exc).__name__, exc)
        return None


# How long a server that was told to stop has to finish what it is doing.
STOP_SECONDS = 2.0


@contextmanager
def stop_when_told(server: Server, close: Callable[[], None]) -> Iterator[None]:
    """While what is inside runs ``server``, a stop signal (SIGTERM, Ctrl-C)
    ends this process: it finishes the call it is in, runs ``close`` on what it
    holds, and goes.

    Not inside the signal's own handler. That runs wherever the main thread
    is, and in a save it can be inside SQLite, which calls back into Python:
    closing the store there crashed the process and lost the save, and an exit
    raised there was dropped, so the server stayed. The event loop does it. On
    mcp 1.x it runs every call itself, so it comes to this after the one in
    hand. On 2.x a call has a thread of its own, and closing the store under
    one lost its save: it looks again until none is at work.

    And not by an ordinary exit, which waits for the thread that reads the
    pipe, as that waits for the session's next word: once it had answered a
    call, a server told to stop with its pipe still open never went. One that
    a session left behind was there two and a half days later.

    Whatever it is doing, it is ended ``STOP_SECONDS`` after the signal
    (``_last_resort``). Nothing is half-kept by that: a save is one
    transaction, whole or not at all. A server whose pipe closed goes by
    itself, and from then on its process answers signals as it did before: it
    may have more to do."""

    def go() -> None:
        if server.calls_in_hand:
            asyncio.get_running_loop().call_later(0.02, go)
            return
        try:
            close()
        finally:
            os._exit(0)

    def told(signum: int, frame: Any) -> None:
        _last_resort()
        try:
            asyncio.get_running_loop().call_soon_threadsafe(go)
        except RuntimeError:  # it isn't serving, and can leave as anything does
            sys.exit(0)

    before = {number: signal.signal(number, told) for number in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    except SystemExit:
        close()
        raise
    finally:
        for number, handler in before.items():
            signal.signal(number, handler or signal.SIG_DFL)


def _last_resort() -> None:
    """End this process ``STOP_SECONDS`` from now, whatever it is in. The timer
    needs nothing of Python's, which a call that never comes back may hold."""
    faulthandler.dump_traceback_later(STOP_SECONDS, file=open(os.devnull, "w"), exit=True)


def close_runtime() -> None:
    """Close the simple tools' runtime, unless another thread is still at work
    with it (``start_warm_up``): a connection closed under one can crash."""
    if not _runtime_lock.acquire(timeout=STOP_SECONDS / 2):
        return
    try:
        if _runtime is not None:
            _runtime.close()
    finally:
        _runtime_lock.release()


def run_simple_server(
    *,
    db_path: str | None = None,
    agent_id: str | None = None,
    person_id: str | None = None,
    project_scope: str | None = None,
) -> None:
    """Start the simple MCP server in stdio mode."""

    this_process_stays()
    configure_runtime(
        db_path=db_path,
        agent_id=agent_id,
        person_id=person_id,
        project_scope=project_scope,
    )
    give_this_memorys_rules(simple_mcp)
    answerer = start_cue_answerer()
    start_warm_up()

    def close() -> None:
        logger.info("Shutting down Mnemos simple MCP server...")
        if answerer is not None:
            answerer.stop()
        close_runtime()

    with stop_when_told(simple_mcp, close):
        logger.info("Mnemos simple MCP server starting with tools: %s", ", ".join(SIMPLE_TOOL_NAMES))
        simple_mcp.run()
