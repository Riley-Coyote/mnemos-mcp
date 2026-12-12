"""The keep reminder: one question, once a session, when nothing was kept.

The hooks bring memory in (the wake, the cue) and never write any. What a
session leaves depends on the agent remembering to keep it, and a working
session often ends with nothing kept: the next one wakes to where things
stood before it. A person who added a hook that asked once, when a working
session had kept nothing, saw their store double (a user's report, Nov 2026).

So Claude Code's ``Stop`` hook (``mnemos hook stop``) looks, each time the
agent finishes a reply, at two things, and only reads:

- **Did this session do real work?** Its transcript holds at least
  ``MIN_TOOL_USES`` tool calls, or ``MIN_PERSON_TURNS`` messages from the
  person. Mnemos's own tools don't count as work.
- **Did it keep anything?** Any note, memory, handoff, correction, journal
  entry or note to the person in the store signed with this session's id
  (Claude Code gives its MCP servers and their shells the same id it gives its
  hooks, ``CLAUDE_CODE_SESSION_ID``), or any call in the transcript to one of
  Mnemos's tools that keeps something (``KEEPING_TOOLS``). The second also
  covers a shared capture, which carries no session, and a server whose
  session id went stale.

Real work and nothing kept: it asks, once (``REMINDER``), through the hook's
``additionalContext``, which Claude Code shows the agent as hook feedback and
continues the turn on. "Nothing worth keeping" is a full answer. Once it has
asked, or seen something kept, it is settled for the session, in the cue's
per-session file (``SeenFile``'s ``keep``), and never asks again.

It never asks in a session no one is attending (``attended``): a scripted
``claude -p``, or an app driving Claude Code, would take the reminder's turn
for its answer. Nor while ``stop_hook_active`` (the turn is already continuing for
a Stop hook: Claude Code's own guard against a loop), nor while background
work the turn is waiting on is still running. It never opens a store that isn't
there, writes nothing to one, and any failure, or running out of time, is
silence and exit 0.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

# What counts as a session that did real work.
MIN_TOOL_USES = 10
MIN_PERSON_TURNS = 6

# The whole hook's time, from its start; past it, it says nothing. Claude Code
# waits on Stop hooks before the turn ends, so this stays short.
STOP_BUDGET = 1.5
# The command's own hard stop (Claude Code's timeout for it is longer:
# ``cli.STOP_HOOK_TIMEOUT``).
STOP_HARD_SECONDS = 2.0

# Mnemos's tools that keep something. Any of them called in the session's
# transcript counts as keeping, as does any row signed with the session.
KEEPING_TOOLS = frozenset({"capture", "correct", "handoff", "journal", "note", "reflect"})
_MNEMOS_TOOL = re.compile(r"(?:^|__)mnemos_([a-z]+)$")

# (table, column) holding the harness session that wrote each row.
SIGNED_ROWS = (
    ("hypomnema_entries", "author_session"),
    ("engrams", "author_session"),
    ("versions", "author_session"),
    ("beliefs", "author_session"),
    ("journal_entries", "session_id"),
    ("notes", "session_id"),
)

REMINDER = (
    "From your memory, once this session: you've done real work here and kept "
    "none of it yet. If something is worth keeping (a decision, something you "
    "learned, where things stand), keep it now with mnemos_capture, or "
    "mnemos_handoff for where you left off. If nothing is, that's a fine "
    "answer: just stop, no need to say so."
)


def attended(env: Mapping[str, str]) -> bool:
    """Whether someone is there for this session. Claude Code says so in
    ``CLAUDE_CODE_SESSION_ATTENDED`` (``0`` for ``claude -p``); where it
    doesn't, an SDK entrypoint (``sdk-cli``, ``sdk-py``, ...) means a program
    is driving it."""
    said = (env.get("CLAUDE_CODE_SESSION_ATTENDED") or "").strip()
    if said:
        return said != "0"
    return not (env.get("CLAUDE_CODE_ENTRYPOINT") or "").strip().startswith("sdk-")


class _OutOfTime(Exception):
    pass


def _check(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise _OutOfTime()


def stop_hook(
    payload: Mapping[str, Any],
    *,
    db_path: str,
    agent_id: str,
    person_id: str,
    project_scope: str,
    environ: Mapping[str, str] | None = None,
    deadline: float | None = None,
) -> str:
    """What ``mnemos hook stop`` gives the agent for one finished reply: the
    reminder, or ``""``. Never raises."""
    try:
        return _stop_hook(
            payload, db_path=db_path, agent_id=agent_id, person_id=person_id,
            project_scope=project_scope, environ=environ,
            deadline=deadline if deadline is not None else time.monotonic() + STOP_BUDGET,
        )
    except Exception:
        return ""


def _stop_hook(
    payload: Mapping[str, Any],
    *,
    db_path: str,
    agent_id: str,
    person_id: str,
    project_scope: str,
    environ: Mapping[str, str] | None,
    deadline: float,
) -> str:
    from .authorship import clean_session_id
    from .cue import SeenFile, scope_key

    env = os.environ if environ is None else environ
    event = payload.get("hook_event_name")
    if event is not None and event != "Stop":
        return ""
    if payload.get("stop_hook_active"):
        return ""  # already continuing for a Stop hook: never again in this turn
    if not attended(env):
        return ""
    # The thread that is stopping, as the session-start and prompt hooks name
    # it: a Codex subagent's own, else the session's.
    from .attribution import hook_origin

    session = hook_origin(payload).get("thread_id") or clean_session_id(
        env.get("CLAUDE_CODE_SESSION_ID")
    )
    if not session:
        return ""
    db = Path(db_path).expanduser()
    if not db.is_file():
        return ""  # no memory yet: nothing to remind about, and none is made
    seen_file = SeenFile(session, scope_key(str(db), agent_id, person_id, project_scope))
    if seen_file.read()["keep"]:
        return ""  # settled for this session
    if payload.get("background_tasks"):
        return ""  # the turn waits on work still running: ask when it's done
    if _signed_by(db, session, deadline):
        seen_file.record((), keep="kept")
        return ""
    transcript = payload.get("transcript_path")
    if not isinstance(transcript, str) or not transcript.strip():
        return ""
    work = read_transcript(Path(transcript).expanduser(), deadline)
    if work is None:
        return ""
    if work["kept"]:
        seen_file.record((), keep="kept")
        return ""
    if work["tool_uses"] < MIN_TOOL_USES and work["person_turns"] < MIN_PERSON_TURNS:
        return ""
    _check(deadline)
    seen_file.record((), keep="reminded")
    return REMINDER


def _signed_by(db: Path, session: str, deadline: float) -> bool:
    """Whether any row in the store at ``db`` was written by ``session``.
    Read-only: the store is opened as SQLite's read-only, and a table this
    store doesn't have is skipped."""
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA busy_timeout = 200")
        conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        for table, column in SIGNED_ROWS:
            _check(deadline)
            try:
                row = conn.execute(
                    f"SELECT 1 FROM {table} WHERE {column} = ? LIMIT 1", (session,)
                ).fetchone()
            except sqlite3.OperationalError as exc:
                if "no such" in str(exc):
                    continue
                raise
            if row is not None:
                return True
        return False
    finally:
        conn.close()


def read_transcript(path: Path, deadline: float) -> dict[str, Any] | None:
    """What a Claude Code session's transcript says it did: its tool calls
    (Mnemos's own left out), the person's messages (notices Claude Code wrote
    itself left out), and whether it called a Mnemos tool that keeps
    something (``kept``). ``None`` when it can't be read in time. Only the
    session's own lines count, not a subagent's (``isSidechain``)."""
    from .cue import generated_notice

    tool_uses = person_turns = 0
    try:
        handle = path.open("rb")
    except OSError:
        return None
    with handle:
        for count, raw in enumerate(handle):
            if count % 200 == 0 and time.monotonic() >= deadline:
                return None
            if b'"assistant"' not in raw and b'"user"' not in raw:
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(entry, dict) or entry.get("isSidechain") or entry.get("isMeta"):
                continue
            message = entry.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if entry.get("type") == "assistant" and isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_use":
                        continue
                    name = block.get("name")
                    mnemos = _MNEMOS_TOOL.search(name) if isinstance(name, str) else None
                    if mnemos is None:
                        tool_uses += 1
                    elif mnemos.group(1) in KEEPING_TOOLS:
                        return {"tool_uses": tool_uses, "person_turns": person_turns, "kept": True}
            elif entry.get("type") == "user":
                text = _person_words(content)
                if text and not generated_notice(text):
                    person_turns += 1
    return {"tool_uses": tool_uses, "person_turns": person_turns, "kept": False}


def _person_words(content: Any) -> str:
    """The words of a user line the person wrote; ``""`` for a tool's result."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return ""
        return " ".join(
            str(b.get("text") or "") for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        ).strip()
    return ""
