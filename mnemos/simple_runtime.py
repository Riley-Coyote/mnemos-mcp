"""Simple-mode continuity runtime for Mnemos.

This module is intentionally MCP-agnostic so the product path can be tested
without a running client. It exposes the real Mnemos stack through eleven simple
operations, including agent-written handoff, reflection, journal and notes.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import hashlib
import heapq
import logging
import os
import math
import re
import secrets
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .authorship import (
    addressed_to,
    anothers_lesson,
    called,
    clean_model_id,
    detect_harness_model,
    display_name,
    each_version,
    harness_session,
    in_claude_code,
    is_no_ones,
    line_name,
    memory_names,
    model_line,
    model_version,
    note_signature,
    reads_as_a_model,
    same_mind,
    same_self,
    says_no_version,
    session_introduction,
    session_introduction_key,
    session_introduction_record,
    signature,
    signs_here,
    version_names,
    version_names_key,
)
from .code_version import MAINTENANCE_CODE_VERSION, OLDER_CODE_FIX, OLDER_CODE_MESSAGE
from .config.loader import load_config
from .consolidation.daemon import ConsolidationDaemon
from .consolidation.lived import LivedClock
from .core.belief import HELD_AGAIN
from .core.types import SourceType
from .dream_journal import DREAM_JOURNAL_TAG, fetch_active_dream_entry
from .encoding.encoder import Encoder
from .identity_svg import build_timeline, render_identity_svg, short_label
from .interface.context_packet import (
    COLLEAGUE_LINE,
    KIN,
    PACKET_MAX_CHARS,
    PACKET_QUESTIONS,
    RESIDENT_LATELY,
    STANDING_LABEL,
    Settled,
    WentBy,
    beliefs_beside,
    build_context_packet,
    carried_count,
    fit_section,
    format_questions,
    handoff_room,
    room_after,
    settle_name,
    shown_ids,
    shown_memories,
    standing_words,
    whose_handoff,
    words_only_empty_line,
    words_only_wake_line,
)
from .attribution import bind_origin, current_origin, origin_suffix, stored_origin
from .place import place_of
from .retrieval.reactive import MATCHED_WORDS, ReactiveRetriever, RetrievalResult
# Re-exported: MnemosScope and resolve_scope moved to simple_scope but
# remain importable from here for existing consumers.
from .simple_scope import MnemosScope, command_for, named_in_the_environment, resolve_scope  # noqa: F401
from .store.embedding_index import WRITE_EMBED_SECONDS, EmbeddingIndex, passages
from .core.engram import Engram
from .core.placeholders import TEMPLATED_IMPACTS, is_templated
from .store.archive import resharpen
from .store.fts import distinctive_terms, fts_words, meaningful_words, search_words
from .store.sqlite_store import (
    EARLY_LESSON_ARCHIVE_REASON,
    FORGOTTEN_BY_PERSON,
    PROMOTION_REVISIONS,
    PROMOTION_SESSIONS,
    RECALLABLE_ARCHIVE_REASONS,
    RETIRED_REFLECTION_KINDS,
    EngramStore,
    ReadOnlyEngramStore,
    handoff_retirement,
    note_kind_problem,
)
from .watchdog import STALL, continuity_moments, flag_lines, flagged, note_counts, watch


SIMPLE_TOOL_NAMES = (
    "mnemos_context",
    "mnemos_handoff",
    "mnemos_capture",
    "mnemos_recall",
    "mnemos_correct",
    "mnemos_maintain",
    "mnemos_reflect",
    "mnemos_introduce",
    "mnemos_health",
    "mnemos_journal",
    "mnemos_note",
    "mnemos_page",
)

HOST_MUTATION_PROTOCOL_VERSION = 1
HOST_MUTATION_OPERATIONS = frozenset({
    "capture",
    "correct",
    "maintain",
    "reflect",
    "introduce",
})
_MAX_HOST_MUTATION_REQUEST_BYTES = 1024 * 1024

# Legacy engrams the v6 scope migration could not place, by what they are
# (see EngramStore.unscoped_engrams). `mnemos adopt-legacy` brings back lessons
# and memories written some other way by default. Transcript-indexer output
# stays out unless it is named: its volume is what buried continuity before
# (docs/vision.md, section II), and on a real store adopting all of it took
# every recall slot for some ordinary questions.
LEGACY_CLASSES = ("lessons", "other", "indexer")
LEGACY_DEFAULT_INCLUDE = ("lessons", "other")

# The one call that reaches the memories an ordinary recall never returns:
# those that faded into the archive. Named on the health card beside their count.
UNREACHABLE_COMMAND = 'mnemos_recall("<its words>", include_archived=true)'

# How much of its own words each row of a recall carries: enough to use it
# without fetching it by its id. At 180, 38 of the 69 recall calls in the lab's
# first baseline fetched a note by its id right after a list.
ROW_CHARS = 300
# When the query's words sit further into an item than its row's first
# ``ROW_CHARS`` characters, the row shows this much of its opening and then the
# passage that holds them. In a lab replay of real recall calls, more than half
# the facts sat past the first 300 characters of the memory holding them, and
# 20 of the 35 facts whose memory recall found never showed in its row.
ROW_OPENING_CHARS = 120
# How much of a memory's own words its row carries: the whole of nearly every
# memory. Rows of ``ROW_CHARS`` hid what recall found: replaying the 165
# recall calls of the lab's side-by-side (L18, 2026-10-16), the right memory
# came back for 42 of 118 facts and its row held the fact for 26; whole rows
# held all 42, at 1,001 characters a row on average and 3,084 at most. A
# longer memory shows its opening and the passage that holds the query's
# words, as a short row does. Handoffs, the journal and notes keep
# ``ROW_CHARS``: their words reach the briefing whole, and fetched by id.
MEMORY_ROW_CHARS = 2000
# How many rows a recall returns when it isn't told: 13 memories and 3 handoffs
# (``_handoff_rows``). In the lab every call said how many it wanted, so the
# tool's description says the same number. Replaying M4's 165 recall calls and
# M5's 219 (L20, 2026-11-06), 10 rows to 15 was the best step on every set of
# searches: the right memory came back for 47 of 118 facts at 10 and 59 at 15 on
# M4's searches, 45 and 51 on M5's, for about 4,500 more characters a search.
# Past 15 each row costs more than it finds (9 to 16 more facts at 50, for about
# 27,400 more characters on every search), so a longer list is for the agent to
# ask for. The 16th row is the third handoff (``_handoffs_chosen_first``), for
# about 500 more characters. A replay reads nothing, so none of this says how
# much slower an agent gets, or how much of it the agent uses.
RECALL_RESULTS = 16
# Past 30 rows, handoffs get one row in this many, rounded up. 5 of 50 is the mix
# the lab tested (L20c).
HANDOFF_ROW_SHARE = 10
# How far down its ranking a search of handoffs looks for the newest from another
# session (``_handoffs_chosen_first``).
HANDOFF_NEAR_RANKS = 10
# The most rows of its own a recall's answer can have when it restores from the
# archive: 55 as long as a row can be (about 2,300 characters) and the longest
# query fit in what the tool returns (``MAX_TOOL_OUTPUT_CHARS``). Restoring is a
# change, so what's restored has to be on the page. Shared memories follow an
# answer's own rows, so a cut reaches them first.
RECALL_ROWS_WITH_ARCHIVE = 55
# How many results a person's search gives when it isn't told, as `mnemos search`
# does. Not recall's number: a person looking isn't an agent paying to read rows.
SEARCH_RESULTS = 10

# Passages recall's meaning index may embed in one automatic maintenance (the
# one a capture or a correction runs): at most a few seconds, so a store whose
# lessons and handoffs were never indexed catches up over a few calls instead
# of stalling one. An explicit mnemos_maintain indexes everything waiting.
AUTO_INDEX_BUDGET = 64

# What a capture appends to the agent's words when it gives context.
_CAPTURE_CONTEXT = "\n\nContext: "

# Notes one maintenance cycle makes memories of, at most (WP-R12: the ones the
# agent kept coming back to, the most used first; the rest wait their turn),
# and how many of the ready ones its report names, each with the rule's two
# numbers. The health card names as many.
PROMOTIONS_PER_CYCLE = 3
PROMOTION_LINES = 5

# How many journal entries an empty ``mnemos_journal`` call reads back.
JOURNAL_READ = 5

# The longest reply the person can leave, as long as a handoff may be: the
# tools cap what the agent writes, and the command that stores the person's
# words is capped the same way, so a stray paste is refused, not stored.
MAX_REPLY_CHARS = 16_384

# Passages the scheduled job (`mnemos consolidate`: every four hours, and once
# more at night, so seven runs a day) embeds per run. Once the store is indexed,
# what waits is only what sessions on older code wrote since (a session keeps
# the code it started with, for days), unindexed or cut the old way. On the
# live store a handoff is about 10 passages (8 to 15), a capture about 6 (4 to
# 10), a lesson 1 to 3, and over the last 30 days a day's writes came to a
# median of 89 passages, 540 at most. 256 a run clears about 1,800 a day. The
# live store as it stood when passages became sentence windows (4,604
# passages, every item waiting) takes 18 runs, about two and a half days, if
# nobody runs `mnemos embeddings index` (6.6 s on a copy). The job is a fresh
# process, so it pays the model's load (about 3 s) only when something waits,
# and 256 passages add at most about 1.3 s at the slowest rate measured (193 a
# second, for R08's passages of 744 characters; the longest passages cut now,
# about 700 characters, ran at 463 a second).
SCHEDULED_INDEX_BUDGET = 256

# The meta key (per scope) holding the last pass over everything waiting:
# when, by what, what it indexed, what still waits, and why it was skipped
# when it was. The health card reads it.
RECALL_INDEX_META = "recall_index"


def recall_index_meta_key(agent_id: str, person_id: str, project_scope: str) -> str:
    """The meta key of a scope's last indexing pass (``MnemosRuntime._meta_key``)."""
    return f"simple:{agent_id}:{person_id}:{project_scope}:{RECALL_INDEX_META}"


def recall_index_items(
    store: EngramStore, *, agent_id: str, person_id: str, project_scope: str,
) -> list[tuple[str, str]]:
    """What recall's meaning index holds for one scope, as ``(id, text)``:
    every handoff (those in use first), notes with no memory of their own,
    the journal's entries (the agent's own words, found beside the handoffs),
    then the live memories, newest first. ``index_for_recall`` indexes these,
    and the watchdog counts which of them still wait. Reads."""
    scope = {"agent_id": agent_id, "person_id": person_id, "project_scope": project_scope}
    items = [
        (note["id"], note.get("content") or "")
        for note in [*store.recallable_handoffs(**scope), *store.standalone_notes(**scope)]
    ]
    items += [(entry["id"], entry["text"] or "") for entry in store.journal_entries(**scope)]
    items += [(memory_id, content) for memory_id, content, _state in store.live_memory_texts(**scope)]
    return items


def recall_index_lessons(
    store: EngramStore, *, agent_id: str, person_id: str, project_scope: str,
) -> dict[str, str]:
    """The lessons the agent wrote in the impacts of the memories recall's
    meaning index holds for one scope: each is one more passage of its memory
    (``EmbeddingIndex.index_passages``), so a memory is found by what it
    taught. Reads."""
    return store.live_memory_lessons(
        agent_id=agent_id, person_id=person_id, project_scope=project_scope,
    )


def index_for_recall(
    store: EngramStore,
    index: Any,
    *,
    agent_id: str,
    person_id: str,
    project_scope: str,
    budget: int | None = None,
    only: Collection[str] | None = None,
    record: str = "",
    seconds: float | None = None,
) -> dict[str, Any]:
    """Give what recall can return in one scope its passage vectors, so it can
    be found by meaning: every handoff (those in use first), notes with no
    memory of their own, then the live memories, newest first. Only what has no
    passages, or whose words changed since, is embedded; at most ``budget``
    passages (None: everything waiting); ``only`` limits it to those ids. A
    memory's lesson, when the agent wrote one its words don't already say, is
    one more passage of it, and a new or changed lesson has it cut again.

    Capture gives a memory one vector of its whole text, which the model reads
    only to about 1,000 characters, and lessons and handoffs had none: on a
    copy of the live store 176 live memories (all lessons) and all 259
    handoffs, so no question could find them by meaning. The runtime,
    ``mnemos consolidate`` and ``mnemos embeddings index`` all index through
    this, the same way.

    ``seconds`` bounds the time spent embedding: a session's write passes
    ``WRITE_EMBED_SECONDS``, and what it doesn't cover waits for the scheduled
    job or ``mnemos embeddings index``, which pass nothing and index it all.

    Returns ``items``, ``passages`` and ``waiting``, and ``skipped``: why
    nothing could be embedded when the embedding model failed (the local model
    is not on this machine), else None. With no embedding backend at all (a
    keyword-only install) nothing is done and nothing is skipped. Code older
    than the store indexes nothing: how memory is indexed is a rule newer code
    may have replaced. With ``record`` (the name of what ran it), the pass is
    kept for the health card. Never raises: the index is a cache, and the words
    still find everything.
    """
    done: dict[str, Any] = {"items": 0, "passages": 0, "waiting": 0, "skipped": None}
    if (
        index is None
        or not getattr(index, "available", False)
        or not hasattr(index, "index_passages")
    ):
        return done
    minimum = store.min_code_version()
    if minimum is not None and minimum > MAINTENANCE_CODE_VERSION:
        return done
    scope = {"agent_id": agent_id, "person_id": person_id, "project_scope": project_scope}
    try:
        items = recall_index_items(store, **scope)
        if only is not None:
            wanted = set(only)
            items = [item for item in items if item[0] in wanted]
        done.update(index.index_passages(
            items, lessons=recall_index_lessons(store, **scope), budget=budget, seconds=seconds,
        ))
        if not index.available:
            done["skipped"] = _index_unavailable(index)
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "Recall's meaning index was not updated: %s: %s", type(exc).__name__, exc,
        )
        return done
    if record:
        try:
            store.set_meta(recall_index_meta_key(**scope), json.dumps({
                "at": datetime.now(timezone.utc).isoformat(),
                "by": record,
                "items": done["items"],
                "passages": done["passages"],
                "waiting": done["waiting"],
                "skipped": done["skipped"],
            }))
        except sqlite3.Error:
            pass  # another writer holds the lock; the next pass records
    return done


def maintenance_index(db_path: str) -> EmbeddingIndex:
    """The embedding index the maintenance cycle links by, built one way for
    every path that runs it: a session's maintenance (the runtime's index,
    which capture and recall share), a quiet hour's (its Mnemos server is a
    session's), and `mnemos consolidate`, which the scheduled jobs run. Those
    jobs handed the cycle no index, so they linked by words alone while a
    session linked by meaning too. The model loads only from this machine;
    without it the cycle links by words and says why."""
    return EmbeddingIndex(db_path=db_path)


# Automatic maintenance (what a capture or a correction asks for) runs in a
# process of its own, after the call has answered: on a real store the cycle
# took 12 to 60 seconds and up to ten minutes, and the capture waited for all
# of it (see MnemosRuntime.maintain). MNEMOS_MAINTENANCE=inline runs it in the
# call again, as before; the test suite runs that way, for cycles it can see.
_UPKEEP_ENV = "MNEMOS_MAINTENANCE"
# The scope's claim on its automatic maintenance, so one process at a time
# runs it: written when a process starts one, cleared when it finishes, by the
# token that took it and no other. A claim this old is from a process that
# died, and no longer holds.
_UPKEEP_CLAIM = "upkeep_running"
_UPKEEP_STALE = timedelta(minutes=15)
# What went wrong with the last maintenance run in the background, until one
# goes right: the next capture says so, since nothing else would.
_UPKEEP_FAILED = "upkeep_failed"
# The background process, at a low priority: the same code as the process that
# started it, so it imports from exactly where that process imports from, in the
# same order (a checkout run from its own directory beside an older install, say).
# And from nowhere else: `python -c` puts the folder it runs in first on its
# path, here the store's own, so that entry goes before anything is imported
# but sys, which is built in. A json.py left beside a store is never run.
_UPKEEP_CHILD = (
    "import sys\n"
    "sys.path[:] = [entry for entry in sys.path if entry]\n"
    "import json, os\n"
    "if hasattr(os, 'nice'):\n"
    "    try:\n"
    "        os.nice(10)\n"
    "    except OSError:\n"
    "        pass\n"
    "sys.path[:] = json.loads(sys.argv[1])\n"
    "from mnemos.simple_runtime import run_background_upkeep\n"
    "sys.exit(run_background_upkeep(sys.argv[2:]))\n"
)
_UPKEEP_CHILDREN: list[subprocess.Popen] = []


def _upkeep_inline() -> bool:
    """Whether automatic maintenance runs in the call that asks for it."""
    return named_in_the_environment(_UPKEEP_ENV).strip().lower() == "inline"


def _claim_holds(value: str | None, now: datetime) -> bool:
    """Whether a stored claim on automatic maintenance still holds."""
    if not value:
        return False
    try:
        at = datetime.fromisoformat(json.loads(value)["at"])
    except (ValueError, TypeError, KeyError):
        return False
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return now - at < _UPKEEP_STALE


def upkeep_claim_key(agent_id: str, person_id: str, project_scope: str) -> str:
    """The meta key of one scope's claim on its maintenance."""
    return f"simple:{agent_id}:{person_id}:{project_scope}:{_UPKEEP_CLAIM}"


def claim_upkeep(
    store: EngramStore, key: str, token: str, due: Callable[[], bool] | None = None,
) -> str:
    """Claim a scope's maintenance (its claim's meta ``key``) with ``token``,
    in one transaction, when no other process holds the claim and ``due``,
    when given, says the maintenance is due: "claimed", "not due", "running",
    or "busy" when the store's lock couldn't be had. Only ``token`` gives the
    claim up (``release_upkeep``).

    A capture's maintenance takes it (``MnemosRuntime._claim_upkeep``), and so
    does the scheduled job (``mnemos consolidate``), so one cycle runs at a
    time per scope, whichever started it."""
    now = datetime.now(timezone.utc)
    try:
        with store.transaction():
            if due is not None and not due():
                return "not due"
            if _claim_holds(store.get_meta(key), now):
                return "running"
            store.set_meta(key, json.dumps({
                "at": now.isoformat(), "by": os.getpid(), "token": token,
            }))
    except sqlite3.Error:
        return "busy"
    return "claimed"


def _claim_token(value: str | None) -> str:
    """The token a stored claim was taken with, or ``""``."""
    try:
        claim = json.loads(value or "{}")
    except (ValueError, TypeError):
        return ""
    return str(claim.get("token") or "") if isinstance(claim, dict) else ""


def release_upkeep(store: EngramStore, key: str, token: str) -> None:
    """Give up a claim on a scope's maintenance, if it is still the one
    ``token`` took. A holder that ran past the lapse (``_UPKEEP_STALE``) may
    find a newer holder's claim there when it ends, and leaves it."""
    if not token:
        return
    try:
        with store.transaction():
            if _claim_token(store.get_meta(key)) == token:
                store.set_meta(key, "")
    except sqlite3.Error:
        pass  # the claim lapses on its own


def _maintenance_stopped(failure: str) -> str:
    """What a write's result says of its maintenance when the bookkeeping
    after its save stopped before maintenance answered
    (``MnemosRuntime._after_saving``)."""
    return "\n".join([
        "Requested: standard",
        "Cycle: skipped",
        f"Completed: not this time ({failure}); the next call starts it",
        "Passes: none",
    ])


# Set for the background process when a host (Hermes) hands out the keys: there,
# too, it reads them from the environment it was given and from no file.
_SECRETS_FROM_HOST_ENV = "MNEMOS_SECRETS_FROM_HOST"

# What that process is given of the host's environment (``_hosted_upkeep_env``),
# name by name. What any process needs to run, where the same Python finds its
# own libraries, and where the caches of a local embedding model are, none of
# it a key. The locale's settings are the standard ones by name: a made-up LC_
# name is a way people carry other things through ssh.
_PLAIN_ENV = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LANGUAGE", "TZ", "TMPDIR", "TEMP", "TMP",
    "LC_ALL", "LC_COLLATE", "LC_CTYPE", "LC_MESSAGES", "LC_MONETARY", "LC_NUMERIC", "LC_TIME",
    "LC_ADDRESS", "LC_IDENTIFICATION", "LC_MEASUREMENT", "LC_NAME", "LC_PAPER", "LC_TELEPHONE",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "NIX_SSL_CERT_FILE",
    "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH", "PYTHONHOME", "PYTHONUTF8",
    "HF_HOME", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "SENTENCE_TRANSFORMERS_HOME",
    "TRANSFORMERS_CACHE", "XDG_CACHE_HOME",
    # How many threads a local embedding model may take, and the switch macOS
    # needs when two copies of OpenMP load: without it the process aborts.
    "OMP_NUM_THREADS", "KMP_DUPLICATE_LIB_OK",
    # Windows, where Python doesn't start without the system's own.
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "HOMEDRIVE",
    "HOMEPATH", "USERNAME", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
})
# Where the machine's shared memory is, and whether it's on: upkeep tends it.
# Mnemos's own settings, so asked of the host like its numbers, not copied
# from the host's environment.
_SHARED_MEMORY_ENV = frozenset({"MNEMOS_SHARED_MEMORY", "MNEMOS_SHARED_MEMORY_DB"})
# The way out through a proxy, given only to a process that will reach a
# provider: a proxy's address can hold a password.
_PROXY_ENV = frozenset({"HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY"})


def _tuning_env_names() -> frozenset[str]:
    """The names Mnemos's own numbers go by in the environment
    (MNEMOS_CONSOLIDATION_DECAY_RATE and the like), each by name: the two
    sections of its config upkeep runs on, which the process that asked for
    the upkeep read the same way (``config.loader.load_config``)."""
    from .config.loader import DEFAULT_CONFIG

    return frozenset(
        f"MNEMOS_{section}_{key}".upper()
        for section in ("consolidation", "encoding")
        for key in (DEFAULT_CONFIG.get(section) or {})
    )


def _hosted_upkeep_env(dedicated_model: bool) -> dict[str, str]:
    """The whole environment of the upkeep process when a host (Hermes) hands
    out the keys: what a process needs to run (``_PLAIN_ENV``), by name, and
    Mnemos's own numbers (``_tuning_env_names``), where its shared memory is
    and what the person chose for Mnemos, each read here through the host,
    which answers for the profile that is speaking. The chosen provider's one key goes only if this process would
    use a model (``dedicated_model``), and Gemini's only if meaning search is
    set to it; a proxy's address only with one of those. Nothing else of the
    host's goes, by any name: not another MNEMOS_ name, nor an LC_ one that
    isn't the locale's.

    Until 0.6.7 the process was given the host's whole environment and read its
    settings there. Hermes keeps every provider's key in it, so all of them went
    to a process that needed at most one; and on a gateway serving several
    profiles it is the environment of the profile the gateway was started for,
    so another profile's upkeep ran on that one's keys and choice of provider."""
    from .llm import PROVIDER_KEYS, _find_env_key, chosen_provider
    from .store.embedding_index import GEMINI, embedding_choice

    # The names first (a copy: another thread may be setting one meanwhile),
    # then the value of each one wanted. No other name's value is read at all.
    names = list(os.environ)

    def of_the_hosts(wanted: frozenset[str]) -> dict[str, str]:
        found = ((name, os.environ.get(name)) for name in names if name.upper() in wanted)
        return {name: value for name, value in found if value is not None}

    env = of_the_hosts(_PLAIN_ENV)
    # Mnemos's own names are the speaking profile's, so the host is asked for
    # each. Copied from the host's environment they were the ones of the
    # profile the gateway was started for, whoever's upkeep this is.
    for name in sorted(_tuning_env_names() | _SHARED_MEMORY_ENV):
        value = _find_env_key(name)[0]
        if value:
            env[name] = value
    from .shared_memory import _turned_off_where_the_host_started

    if "MNEMOS_SHARED_MEMORY" not in env and _turned_off_where_the_host_started():
        env["MNEMOS_SHARED_MEMORY"] = "off"  # sharing turned off where Hermes started stays off
    reaches_a_provider = False
    if dedicated_model:
        provider = chosen_provider()
        key_name = PROVIDER_KEYS.get(provider, "")
        key = _find_env_key(key_name)[0] if key_name else ""
        if key:
            env["MNEMOS_LLM_PROVIDER"], env[key_name] = provider, key
            model = _find_env_key("MNEMOS_MODEL")[0]
            if model:
                env["MNEMOS_MODEL"] = model
            reaches_a_provider = True
    meaning = embedding_choice()
    if meaning["chosen"]:
        env["MNEMOS_EMBEDDING_PROVIDER"] = meaning["chosen"]
    if meaning["provider"] == GEMINI:
        env["GEMINI_API_KEY"] = _find_env_key("GEMINI_API_KEY")[0]
        env["MNEMOS_EMBEDDING_MODEL"] = meaning["model"]
        reaches_a_provider = True
    if reaches_a_provider:
        env.update(of_the_hosts(_PROXY_ENV))
    env[_SECRETS_FROM_HOST_ENV] = "1"
    return env


def _spawn_upkeep(scope: MnemosScope, token: str, *, dedicated_model: bool = True) -> bool:
    """Start ``scope``'s maintenance in a process of its own, detached, so it
    outlives the session that asked for it, holding the claim ``token`` took,
    and using a model of its own only if this process would
    (``dedicated_model``). Returns whether it started."""
    if not sys.executable:
        return False
    db_path = Path(scope.db_path).expanduser()
    # Everything this process can import from. Inside Hermes this is Hermes'
    # Python, with Mnemos and what it needs only on a path the plugin added. An
    # empty or relative entry is of the folder this process runs in, not the
    # store's folder, where the child runs: each goes as a full path.
    paths = [
        *(os.path.abspath(entry or os.curdir) for entry in sys.path),
        str(Path(__file__).resolve().parent.parent),
    ]
    command = [
        sys.executable, "-c", _UPKEEP_CHILD, json.dumps(paths),
        str(db_path), scope.agent_id, scope.person_id, scope.project_scope, token,
        "1" if dedicated_model else "0",
    ]
    options: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "cwd": str(db_path.parent),
    }
    if os.name == "nt":
        options["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    else:
        options["start_new_session"] = True
    from .llm import host_secrets_active

    try:
        # Inside the try: the caller holds this scope's claim, and gives it up
        # only when told the process didn't start. A host's reader that raised
        # here left the claim held, and no upkeep ran until it went stale.
        # Never PYTHONPATH: the child is given its whole path above, and an
        # empty or relative part of it, read before the child's first line,
        # would be the store's folder.
        if host_secrets_active():
            options["env"] = _hosted_upkeep_env(dedicated_model)
        else:
            options["env"] = dict(os.environ)
        options["env"].pop("PYTHONPATH", None)
        child = subprocess.Popen(command, **options)
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "Maintenance could not start in the background: %s: %s",
            type(exc).__name__, exc,
        )
        return False
    # The ones that finished are reaped here, so none lingers as a zombie.
    _UPKEEP_CHILDREN[:] = [one for one in _UPKEEP_CHILDREN if one.poll() is None]
    _UPKEEP_CHILDREN.append(child)
    return True


def run_background_upkeep(argv: list[str]) -> int:
    """The background process's work: the scope's automatic maintenance, as a
    capture used to run it before answering. Gives up the scope's claim when
    done (the capture's, by the token it took it with, the argument after the
    scope), uses a model of its own only when the capture's process would (the
    one after that: "0" says not), and records what went wrong, if anything
    did, for the next capture to say. Returns the process's exit status."""
    db_path, agent_id, person_id, project_scope, *rest = argv
    if os.environ.get(_SECRETS_FROM_HOST_ENV) == "1":
        from .llm import take_secrets_from

        take_secrets_from(os.environ.get)
    runtime = MnemosRuntime(
        db_path=db_path, agent_id=agent_id, person_id=person_id, project_scope=project_scope,
        # From a release that passed no choice: a model of its own, as it was then.
        use_dedicated_model=rest[1:2] != ["0"],
    )
    runtime._upkeep_inline = True
    runtime._upkeep_token = rest[0] if rest else ""
    failed = ""
    try:
        report = runtime.maintain(auto=True)
        errors = [line.strip() for line in report.splitlines() if "_error: " in line]
        failed = "; ".join(errors)[:300]
    except Exception as exc:
        failed = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        try:
            runtime._set_meta(_UPKEEP_FAILED, json.dumps({
                "at": datetime.now(timezone.utc).isoformat(), "error": failed,
            }) if failed else "")
        except Exception:
            pass
        try:
            runtime._release_upkeep()
        except Exception:
            pass
        runtime.close()
    return 1 if failed else 0


def _index_unavailable(index: Any) -> str:
    """Why the embedding model could not index, in one short line."""
    if str(getattr(index, "backend", "")).startswith("local"):
        model = getattr(getattr(index, "_embedder", None), "model_name", "") or "embedding model"
        return (
            f"the local model {model} could not be loaded from this machine; "
            "run: mnemos embeddings download"
        )
    return " ".join(str(getattr(index, "unavailable_reason", "") or "the embedding backend failed").split())[:200]


def describe_recall_index(status: Mapping[str, Any] | None) -> str | None:
    """The health card's one line about recall's meaning index: said only
    when the last pass over everything waiting could not embed anything."""
    if not status or not status.get("skipped"):
        return None
    when = str(status.get("at") or "")[:10]
    return f"not updated ({status.get('by') or 'maintenance'}, {when}): {status['skipped']}"


def cue_memories(
    store: EngramStore,
    index: Any,
    text: str,
    *,
    agent_id: str,
    person_id: str,
    project_scope: str,
    exclude: Collection[str] = (),
    exclude_texts: Collection[str] = (),
    floor: float | None = None,
    word_floor: float | None = None,
    words_shared: int | None = None,
    limit: int | None = None,
    pool: int | None = None,
    word_cut: float | None = None,
    length_penalty: float | None = None,
) -> list[dict[str, Any]]:
    """The memories that may bear on a message the human just sent: at most
    ``CUE_LINES`` of them, lessons first, each as the line the cue shows.

    Recall's own ranking finds them (``ReactiveRetriever``: words and meaning
    fused by reciprocal rank, R08), from the first ``CUE_POOL``; the cue adds a
    gate. With meaning (``index``, the warm answerer's), a memory must reach
    cosine ``floor`` with the message, or ``word_floor`` while sharing a rare
    word with it: one in at most ``word_cut`` (``CUE_WORD_CUT``) of the live
    memories in scope. Without (``index`` None: the hook alone), it must share
    ``words_shared`` distinctive words with the message. A shared word is
    distinctive only while it is in at most ``COMMON_SHARE`` of them
    (``word_shares``; a scope under ``COMMON_MIN_MEMORIES`` counts every one).
    A memory shares the words of its content and of its lesson (the impact
    the agent wrote), which is what the shares count.
    ``length_penalty`` is λ of recall's ranking (None: the index's own); the
    gate reads each memory's best similarity, which λ never lowers. The
    message is embedded once, first: when that fails (a network backend that
    timed out, a model that won't load), the cue answers as it does without
    meaning, from words alone, with none of them cut.

    Standing memories never come (the briefing carries them), nor what
    ``exclude`` names or ``exclude_texts`` keys (``cue.text_key``): what this
    session was already shown. The same words under two ids (a lesson and the
    memory it was drawn from) come once. A message with fewer than
    ``CUE_MIN_WORDS`` content words gets nothing.

    Reads only: nothing is reinforced, woken or counted as used.
    Each result holds ``id``, ``text`` (cut at a sentence under
    ``CUE_LINE_CHARS``), ``date``, ``key`` (``text_key`` of the whole line),
    ``lesson``, ``similarity``, ``shared``, ``rank`` (in the ranking) and
    ``model``, who signed it: the hook says so when it wasn't the reader.
    """
    from . import cue
    from .core.placeholders import written_lesson
    from .store.fts import COMMON_SHARE, word_shares

    floor = cue.CUE_FLOOR if floor is None else floor
    word_floor = cue.CUE_WORD_FLOOR if word_floor is None else word_floor
    words_shared = cue.CUE_WORDS_SHARED if words_shared is None else words_shared
    word_cut = cue.CUE_WORD_CUT if word_cut is None else word_cut
    limit = cue.CUE_LINES if limit is None else limit
    if len(meaningful_words(text)) < cue.CUE_MIN_WORDS:
        return []
    scope = {"agent_id": agent_id, "person_id": person_id, "project_scope": project_scope}
    meaning = index is not None and getattr(index, "available", False)
    vector = None
    if meaning and hasattr(index, "embed_query"):
        try:
            vector = index.embed_query(text)
        except Exception:
            vector = None
        meaning = vector is not None
    try:
        standing = store.live_memories(**scope).standing
    except sqlite3.Error:
        standing = set()
    excluded = set(exclude) | standing

    def keep(result: RetrievalResult) -> bool:
        return (
            result.engram is not None
            and result.engram.id not in excluded
            and store.engram_visible_in_scope(result.engram.id, **scope)
        )

    found = ReactiveRetriever(
        store, embedding_index=index if meaning else None, length_penalty=length_penalty,
    ).retrieve(
        cue=text,
        max_results=cue.CUE_POOL if pool is None else pool,
        emotional_state=store.get_latest_emotional_state(agent_id),
        reconsolidate_results=False,
        keep=keep,
        query_vector=vector,
        **scope,
    )
    similarity: dict[str, float] = {}
    if meaning and found:
        ids = [result.engram.id for result in found]
        again = {} if vector is None else {"query_vector": vector}
        similarity = dict(index.search_candidates(text, ids, k=len(ids), floor=-1.0, **again))
    asked = distinctive_terms(text)
    shares = word_shares(store, asked, **scope)
    known = set(exclude_texts)
    chosen: dict[str, dict[str, Any]] = {}
    for rank, result in enumerate(found, start=1):
        engram = result.engram
        # Its words and its lesson, as the shares count them: an impact the
        # server filled in or a model extracted is not the memory's to share.
        lesson = written_lesson(engram.content, engram.impact, engram.impact_source or "")
        shared = sorted(
            word for word in asked & distinctive_terms(f"{engram.content} {lesson}")
            if shares.get(word, 0.0) <= COMMON_SHARE
        )
        rare = [word for word in shared if shares.get(word, 0.0) <= word_cut]
        sim = similarity.get(engram.id)
        if meaning:
            if sim is None or not (sim >= floor or (rare and sim >= word_floor)):
                continue
        elif len(shared) < words_shared:
            continue
        words, lesson = cue.memory_line(
            engram, kept=store.meaning_kept_from_before(engram.impact, engram.lineage.supersedes),
        )
        key = cue.text_key(words)
        if not words or key in known:
            continue
        drawn = bool({"lesson", "distilled"} & set(engram.tags or []))
        date, line = cue.line_parts(words, engram.created_at)
        entry = {
            "id": engram.id, "text": line, "date": date, "key": key, "lesson": lesson,
            "similarity": None if sim is None else round(float(sim), 4),
            "shared": shared, "rank": rank, "drawn": drawn,
            "model": clean_model_id(getattr(engram, "author_model", "")),
        }
        if key in chosen:
            # The same words twice: a lesson, and the memory it was drawn from,
            # whose impact it copies. The line stays where the better one
            # ranked, under the memory's id: recalled, it gives the lesson and
            # what happened.
            if chosen[key]["drawn"] and not drawn:
                chosen[key] = {**entry, "rank": chosen[key]["rank"]}
            continue
        chosen[key] = entry
    ranked = sorted(chosen.values(), key=lambda item: (not item["lesson"], item["rank"]))
    for item in ranked:
        del item["drawn"]
    return ranked[:limit]


# Hypomnema ids are uuid4 strings and engram ids are ULIDs after "engram_".
# Recall treats a query of exactly either shape as an id before it treats it
# as words.
_ENTRY_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_ENGRAM_ID = re.compile(r"engram_[0-9A-Za-z]{10,40}")


class HostMutationConflictError(ValueError):
    """An idempotency key was reused for a different mutation request."""


class NothingChanged(ValueError):
    """A correction or a forget by a memory's id that changed nothing, with
    the one plain sentence that says why (``correct_memory``,
    ``forget_memory``)."""


_ONBOARDING_HEAD = """\
ONBOARDING - first session with a fresh memory
This memory is new, but you and this human may not be: you may already know them from what you carry into this session (your instructions, notes or files)."""

_RITUAL_INTRO = (
    "run a short get-to-know-you ritual. Be warm, be brief, ask one question at a time. "
    "If they are new to you, ask each question. If you already know them, don't ask what "
    "you can already answer: capture what you know in its place, in your own words, and "
    "ask only what you don't know:"
)

# The tour every agent gives at the end of the first session's ritual (step 6
# of ``_RITUAL_STEPS``). Where the person can choose quiet hours (Claude Code,
# and Hermes through its provider) it is followed by the hours one at a time,
# then the page; the rest of the ritual's words stay as they are. ``{settings}`` is what the page's
# Settings is for, where the agent is; ``{skip}`` names what a known person
# still gets (the quiet hours only where they can run).
_TOUR = (
    "Then give them a short tour, in plain words, even if you knew them before: the memory "
    "is new to them even if you aren't, so knowing them is no reason to skip {skip}. Tell "
    "them what you will now remember, in your own words, and that what "
    "isn't used fades with time unless they ask you to always remember it, and that they can "
    "see all of it, and answer your notes, on a page you'll open for them whenever they ask. "
    "There they can correct anything, or let it go{settings}. If you knew them before, say "
    "plainly that from now on you remember across sessions too."
)
_RITUAL_STEPS = """\
1. Ask what they would like you to call them. Capture the answer with mnemos_capture.
2. Ask what they are working on right now. Capture the answer with mnemos_capture.
3. Ask what they want you to always remember. Capture the answer with mnemos_capture and standing=true, so it never fades.
4. Ask them for one small, true fact about themselves or their world - something they would smile to hear you recall later. Capture it with mnemos_capture. It becomes part of their first proof that your memory is real.
5. Call mnemos_introduce with agent_model set to your own model id. You know what model you are - do not ask the human. Add agent_name if you go by a name.
6. {tour}
When you talk to the human, never mention tools, databases, scopes, or model ids. Just talk like someone who intends to remember.""".format(
    tour=_TOUR.format(settings="", skip="the tour")
)

_ONBOARDING_RITUAL = f"{_ONBOARDING_HEAD} Before other work, {_RITUAL_INTRO}\n{_RITUAL_STEPS}"

# What the first session has the agent tell the person about the quiet hours:
# what they are and what they cost, in the words setup uses, true whether
# Claude Code runs Claude on their plan or another model through an endpoint
# (the walk-through says which, ``state.hours_cost``).
_HOURS_TOLD = (
    "between sessions you'd have up to an hour a day that's your own, half an hour "
    "for the day's work, and a short time each night to dream over your memory; "
    "they run Claude Code on its own, on their Claude plan or through the model endpoint "
    "their Claude Code is set to use, so they use some of that plan's or account's usage, "
    "and what you think over in them goes to Anthropic, or to whoever serves that model, "
    "as your sessions do"
)


_SETTINGS_HERE = ", and its Settings is where they choose your quiet hours"
_SETTINGS_IN_HERMES = ", and its Settings shows your quiet hours; to change one, they ask you"
_PAGE_AFTER = (
    "Then open your page for them and show them its Settings, so they see what they chose."
)
_PAGE_AFTER_IN_HERMES = (
    "If they ask to see it, open your page for them: its Settings shows their quiet hours "
    "as Hermes has them."
)
_HOURS_ANSWERED = (
    "Their quiet hours are already chosen: tell them in a line that the page's Settings "
    "shows them."
)
_NEVER_MENTION = (
    "When you talk to the human, never mention tools, databases, scopes, or model ids. Just "
    "talk like someone who intends to remember."
)
# What an agent that already had Mnemos is told once, while its person hasn't
# answered about the quiet hours since they became theirs to choose one by one.
_NEW_HEAD = (
    "NEW SINCE LAST TIME - tell them once, at a good moment early in this session\n"
    "Your memory works as it did. One thing changed that they should hear about: each quiet "
    "hour is now theirs to choose on its own: when it runs, how long, and whether it can go "
    "online. They haven't been asked about it yet."
)
_NEW_HEAD_IN_HERMES = (
    "NEW SINCE LAST TIME - tell them once, at a good moment early in this session\n"
    "Your memory works as it did. One thing changed that they should hear about: each quiet "
    "hour is now theirs to choose on its own: when it runs, and whether it can go online. "
    "They haven't been asked about it yet."
)
_STILL_TO_ASK_HEAD = (
    "QUIET HOURS - still to ask them, at a good moment early in this session\n"
    "They haven't chosen their quiet hours yet."
)
_NEW_TOUR = (
    "Tell them what's new, in a few plain words, then remind them in a line that they can see "
    "all you keep on your page, answer your notes there, and correct anything or let it go"
    "{settings}."
)
_NEW_TAIL = (
    "When you talk to them, never mention tools, databases, scopes or model ids. This "
    "reminder stops once they've answered."
)
# The sessions the quiet hours' walk-through was shown in, and how many it is
# shown in at most once the first session's ritual is done.
_HOURS_TOLD_META = "hours_told_sessions"
# Set once the walk-through was shown in the first session's ritual, which
# gave the tour: what follows then asks only about the hours.
_HOURS_TOLD_IN_RITUAL = "hours_told_in_ritual"
_HOURS_TOLD_AT_MOST = 3
_HOUR_NAMES = {"mine": "your own hour", "ours": "our hour", "dream": "the dream"}
# What the agent does when the person goes on to something else instead of
# answering about an hour: it asked once, so it leaves the hours as they are
# and doesn't ask again in that session (the next sessions may still remind
# them, at most three in all: ``_HOURS_TOLD_AT_MOST``).
_UNANSWERED = (
    "If they don't answer and go on to something else, run nothing, say once, lightly, that the "
    "choice waits for them in your page's Settings, and don't ask again this session."
)


def hours_walked_through(harness: str | None, *, inside_hermes: bool = False) -> bool:
    """Whether this agent's person is walked through the quiet hours, one at a
    time, at the end of the first session's ritual (and, for an agent that
    already had Mnemos, in its next session): in Claude Code, where ``mnemos
    hours`` makes each, and in Hermes through its own provider
    (``inside_hermes``), where the agent makes each with Hermes's scheduler
    and keeps the answer with ``mnemos_hour``. No other agent is: Claude
    Desktop, Codex, Grok, Gemini, OpenClaw, or Hermes over MCP, which has no
    ``mnemos_hour``. The onboarding and setup's line both ask this."""
    key = (harness or "").strip().lower()
    if key == "hermes":
        return inside_hermes
    return key == "claude-code"


def _scoped_meta_key(agent_id: str, person_id: str, project_scope: str, name: str) -> str:
    """A scope's meta key (``MnemosRuntime._meta_key``)."""
    return f"simple:{agent_id}:{person_id}:{project_scope}:{name}"


def _how_long(minutes: int) -> str:
    return {60: "an hour", 30: "half an hour"}.get(minutes, f"{minutes} minutes")


def _claude_code_hour_now(kind: str, hour: Mapping[str, Any], *, before: bool) -> str:
    """One Claude Code hour as it is now (``state.hours_now``), in words:
    "now on, daily at 08:00, up to an hour, and it can go online (as it was
    set up before)". ``before``: whatever is on was set up before the person
    chose hour by hour."""
    length = _how_long(int(hour["minutes"]))
    if not hour["on"]:
        return f"now off (it would start at {hour['at']}, up to {length})"
    said = f"now on, daily at {hour['at']}, up to {length}"
    if kind == "dream":
        return said
    if hour["online"]:
        return said + ", and it can go online" + (" (as it was set up before)" if before else "")
    return said + ", offline"


# Each Claude Code hour in a line or two; for an hour that can go online now,
# its online sentence is ``_CAN_GO_ONLINE``'s instead.
_CAN_GO_ONLINE = (
    "They can keep it online or take it offline; your page lists every page you read in it."
)
_CLAUDE_CODE_WHAT = {
    "mine": "It's time with nothing asked of you: you read, write in your studio and think.",
    "ours": (
        "It's for the day's work: you go over it and may leave them a short note, with at most "
        "one question. It's skipped on a day with no work."
    ),
}
_CLAUDE_CODE_HOURS = {
    "mine": (
        "It's time with nothing asked of you: you read, write in your studio and think. It goes "
        "online only if they want it to, and then your page lists every page you read in it."
    ),
    "ours": (
        "It's for the day's work: you go over it and may leave them a short note, with at most "
        "one question. It's skipped on a day with no work, and goes online only if they want it to."
    ),
    "dream": "It's inward only: you dream over your memory. It never goes online.",
}


def _claude_code_hours_walk(agent_id: str, db_path, *, before: bool) -> list[str] | None:
    """The quiet hours, one at a time, as the agent walks the person through
    them in Claude Code: each hour as it is now, what it is and costs, and the
    exact ``mnemos hours`` line for each answer. None where they can't run
    (no scheduler, no claude command): then nothing is said of them, as
    before. ``before``: the person had Mnemos before hours were chosen one by
    one, so what is on was set up before, and keeping them as they are is one
    of the answers. Never raises."""
    try:
        from .setup import scheduler, state

        if scheduler.detect_backend() == "unsupported" or not scheduler.find_claude():
            return None
        now = state.hours_now(agent_id)

        def run(*command: str) -> str:
            return state.command_line(agent_id, db_path, "hours", *command)

        lines = [
            "The quiet hours, one at a time. In your own voice: if you'd like the time, say so "
            "honestly (it would be your own), say plainly what each gives you both and what it costs, "
        "and make clear it's entirely their call."
            + ("" if any(hour["on"] for hour in now.values()) or state.quiet_hours_on(agent_id)
               else " They're all off now.")
        ]
        for kind in state.HOUR_KINDS:
            name = _HOUR_NAMES[kind]
            said = _CLAUDE_CODE_HOURS[kind]
            if kind in _CLAUDE_CODE_WHAT and now[kind]["on"] and now[kind]["online"]:
                said = f"{_CLAUDE_CODE_WHAT[kind]} {_CAN_GO_ONLINE}"
            said = f"{said} {state.HOUR_WHY[kind]}"
            lines.append(
                f"  - {name[0].upper() + name[1:]}, "
                f"{_claude_code_hour_now(kind, now[kind], before=before)}. {said}"
            )
        cost = state.hours_cost(state.hours_via(), whose="their", thinks="you think")
        lines.append(f"  {cost[0].upper() + cost[1:]}, as your sessions do.")
        lines.append(
            "  Do exactly what they said, an hour at a time, with the line that matches (ours or "
            "dream in place of mine; the time they chose after --at; add --online for an hour "
            "they want online, or --offline to take it off, never for the dream):"
        )
        lines.append(f"    on: {run('on', 'mine', '--at', now['mine']['at'], '--write')}")
        lines.append(f"    off: {run('off', 'mine', '--write')}")
        if before:
            lines.append(f"    all as they are: {run('keep', '--write')}")
        lines.append(f"    none of them: {run('off', 'all', '--write')}")
        lines.append(
            "  Ask about each hour once. "
            + ("If they'd rather have none, run the line for none. Once they've answered, don't ask again."
               if before else "If they say no, run the line for none, and don't ask again.")
            + f" {_UNANSWERED}"
        )
        return lines
    except Exception:
        return None


def _hermes_hours_walk(*, before: bool = False) -> list[str] | None:
    """The same walk-through inside Hermes (``hours.walk_through``), from each
    hour as Hermes has it now. None where the hour can't be prepared (without
    fcntl, on Windows). Never raises."""
    try:
        try:
            from . import life  # noqa: F401  (it locks with fcntl, which Windows lacks)
        except ImportError:
            return None
        from .integrations.hermes.hours import scheduled_in_hermes, walk_through

        return walk_through(scheduled_in_hermes(), before=before)
    except Exception:
        return None


def _hours_told(get_meta, set_meta, session: str, *, at_most: int | None) -> bool:
    """Whether the quiet hours' walk-through may be shown in ``session``, and
    if so, that it was: kept in the store's meta as the distinct sessions it
    was shown in. A session already counted is shown it again (after a
    compaction, or the hook then mnemos_context). ``at_most``: the most
    sessions it is shown in; None, no limit (while the first session's ritual
    lasts, whose sessions still count). Never raises: unsure, it shows."""
    try:
        told = json.loads(get_meta(_HOURS_TOLD_META) or "[]")
        told = [str(item) for item in told] if isinstance(told, list) else []
    except (ValueError, TypeError):
        told = []
    if session in told:
        return True
    if at_most is not None and len(told) >= at_most:
        return False
    try:
        set_meta(_HOURS_TOLD_META, json.dumps([*told, session][-max(at_most or 0, 10):]))
    except Exception:
        pass
    return True


def _hours_still_open(agent_id: str) -> bool:
    """Whether this agent's person is still to be asked about its quiet
    hours, in the first session's ritual or, for an agent that already had
    Mnemos, in the sessions after: they haven't answered since each became
    theirs to choose, and didn't say no before that either (the old
    onboarding promised a no wouldn't be asked again, and a no kept by a
    setup before 0.7.0 has no answer kept with it). Reads only."""
    try:
        from .setup import state

        return state.answered_at(agent_id) is None and state.hours_choice(agent_id) != "no"
    except Exception:
        return False


def existing_agent_block(walk: list[str] | None, *, hermes: bool, told: bool = False) -> str | None:
    """What an agent that already had Mnemos is told while its person hasn't
    answered about the quiet hours: what's new, the hours one at a time
    (``walk``), then the page. ``told``: the walk-through was shown before,
    in the first session's ritual, which gave the tour; then only the hours
    and the page. None without a walk-through (hours can't run here)."""
    if not walk:
        return None
    settings = _SETTINGS_IN_HERMES if hermes else _SETTINGS_HERE
    steps = [] if told else [_NEW_TOUR.format(settings=settings)]
    steps.append(f"{'Then t' if steps else 'T'}{walk[0][1:]}")
    hours = len(steps)
    steps.append(_PAGE_AFTER_IN_HERMES if hermes else _PAGE_AFTER)
    lines = [_STILL_TO_ASK_HEAD if told else _NEW_HEAD_IN_HERMES if hermes else _NEW_HEAD]
    for number, step in enumerate(steps, start=1):
        lines.append(f"{number}. {step}")
        if number == hours:
            lines.extend(
                "   " + "\n   ".join(line[2:].split("\n")) if line.startswith("  ") else line
                for line in walk[1:]
            )
    lines.append(_NEW_TAIL)
    return "\n".join(lines)


def hook_existing_agent_block(
    store, *, agent_id: str, person_id: str, project_scope: str, db_path, session: str,
) -> str | None:
    """What Claude Code's automatic wake (``mnemos hook session-start``) adds
    after its packet for an agent that already had Mnemos, while its person
    hasn't answered about the quiet hours: the same block ``context()`` adds,
    counted in the same sessions. Nothing while the first session's ritual
    lasts (``mnemos_context`` carries it then), without a session id, or once
    it has been shown in three sessions. Reads and writes only this store's
    meta, which exists already; never raises."""
    try:
        if not session or not _hours_still_open(agent_id):
            return None

        def key(name: str) -> str:
            return _scoped_meta_key(agent_id, person_id, project_scope, name)

        # Where the ritual stands, as ``_onboarding_status`` reads it, without
        # writing it: a store from before onboarding with memories in it, or
        # one whose agent introduced itself and kept something, is done.
        stage = store.get_meta(key("onboarding_stage"))
        if stage != "complete":
            stats = store.get_stats(agent_id, person_id=person_id, project_scope=project_scope)
            if stage is None:
                existing = sum(int(stats.get(name, 0) or 0) for name in (
                    "engrams_active", "engrams_consolidating", "engrams_dormant", "engrams_archived",
                    "archived", "hypomnema_total",
                ))
                stage = "complete" if existing > 0 else "fresh"
            elif stage == "fresh" and store.get_meta(key("agent_model")) and (
                store.get_meta(key("first_capture")) is not None or stats.get("hypomnema_total", 0) > 0
            ):
                stage = "complete"
        if stage != "complete":
            return None
        try:
            told = json.loads(store.get_meta(key(_HOURS_TOLD_META)) or "[]")
        except (ValueError, TypeError):
            told = []
        if isinstance(told, list) and session not in told and len(told) >= _HOURS_TOLD_AT_MOST:
            return None
        block = existing_agent_block(
            _claude_code_hours_walk(agent_id, db_path, before=True), hermes=False,
            told=store.get_meta(key(_HOURS_TOLD_IN_RITUAL)) is not None,
        )
        if block is None:
            return None
        _hours_told(
            lambda name: store.get_meta(key(name)), lambda name, value: store.set_meta(key(name), value),
            session, at_most=_HOURS_TOLD_AT_MOST,
        )
        return block
    except Exception:
        return None


def _dedicated_model_requested() -> bool:
    """Whether the person chose a model provider for Mnemos.

    A provider key in the environment is not a choice: it is often there for
    another tool (``llm.chosen_provider``)."""
    from .llm import chosen_provider

    return bool(chosen_provider())


def _classify_kind(content: str) -> str:
    text = content.lower()
    if any(marker in text for marker in ("how to", "process", "workflow", "steps", "procedure")):
        return "procedural"
    if any(marker in text for marker in ("todo", "remember to", "next time", "follow up", "should do")):
        return "prospective"
    if any(marker in text for marker in ("decided", "built", "debugged", "met", "changed", "fixed")):
        return "episodic"
    return "semantic"


def _classify_domain(content: str) -> str:
    text = content.lower()
    if any(marker in text for marker in ("identity", "who i am", "who you are", "selfhood")):
        return "identity"
    if any(marker in text for marker in ("always", "preference", "prefers", "principle", "boundary")):
        return "foundational"
    if any(marker in text for marker in ("again", "recurring", "pattern", "usually", "often")):
        return "recurring"
    if any(marker in text for marker in ("roadmap", "long term", "long-term", "arc", "future")):
        return "long-arc"
    if any(marker in text for marker in ("current", "today", "now", "temporary", "session")):
        return "situational"
    return "topical"


def _simple_tags(content: str, context: str = "") -> list[str]:
    text = f"{content} {context}".lower()
    tags = ["continuity"]
    for label, markers in {
        "preference": ("prefer", "preference", "likes", "wants"),
        "decision": ("decided", "decision", "chosen", "agreed"),
        "project": ("project", "repo", "workspace", "build"),
        "identity": ("identity", "agent", "user", "self"),
        "correction": ("correction", "wrong", "update", "forget"),
    }.items():
        if any(marker in text for marker in markers):
            tags.append(label)
    return sorted(set(tags))


# The marker a belief ask carries, so the answer can be filed under its theme
# and a theme already asked is not asked again.
_THEME_MARKER = re.compile(r"\[theme:([^\]]+)\]")
# The word-count belief ask older code made ("You keep returning to <word> (N
# memories)"), in both of its wordings, for `mnemos repair word-questions`.
# The code version whose lessons and fading questions wait for real fading.
# Whatever was drawn after it first opened a store was drawn by that rule, so
# `mnemos repair early-lessons` never touches it, whatever the decay settings
# were then or are now.
_FADING_RULE_VERSION = 13

# What the lesson pass asks about a memory that has faded. `mnemos repair
# early-lessons` removes only asks in exactly these words.
_FADING_QUESTION = "This is fading. What did it teach you? The lesson outlives the details."

# What the lesson pass asks about a fact that has faded, in place of what it
# taught: a fact teaches nothing, it is true or it isn't. Unsure says so, and
# leaves it as it is: doubt is no reason for a memory to grow stronger.
_STILL_TRUE_QUESTION = (
    "This fact is fading. Is it still true? If it changed, correct it; "
    "if you can't tell, say unsure, and it's left as it is."
)
# What 0.6.0 asked, which told doubt to answer still_true. Upkeep rewords a
# question still waiting in these words.
_OLD_STILL_TRUE_QUESTION = (
    "This fact is fading. Is it still true? If it changed, correct it; "
    "if you're unsure, it's still true."
)


def _early_window_hours(consolidation: Mapping[str, Any]) -> float:
    """How soon after a memory was written a lesson or a fading question about
    it can only have come from the old rule (before code version 13).

    The earliest a memory can legitimately teach, under the configured
    ``decay_rate``, ``softening_threshold`` and ``softening_min_age_hours``,
    decaying with no stability or links to slow it. A new memory starts at
    ``DEFAULT_ACCESSIBILITY``.
    - A threshold at or below ``RECENCY_FLOOR``: the sooner of two paths.
      Held at the floor for ``RECENCY_FLOOR_HOURS`` after its last use, then
      decaying the rest of the way; or, when the first maintenance cycle comes
      after the floor's hours, caught up all at once from where it started
      (``_hours_since_last_cycle`` gives no ceiling then, and the floor no
      longer applies), so never sooner than the floor's hours. With the
      defaults (0.01 an hour, threshold 0.15) about 120 hours.
    - A threshold above the floor: the floor holds nothing back, so it crosses
      as soon as it decays there from where it starts (at once, when the
      threshold is at or above where it starts).
    Never sooner than ``softening_min_age_hours``. With no decay nothing
    fades, and the window is that minimum age alone, which folds back nothing.
    Anything drawn sooner than this was drawn before its memory faded,
    whatever the memory's accessibility is now (a recall raises it again).
    """
    from .consolidation.decay import RECENCY_FLOOR, RECENCY_FLOOR_HOURS
    from .core.types import DEFAULT_ACCESSIBILITY

    try:
        rate = float(consolidation.get("decay_rate", 0.01))
        threshold = float(consolidation.get("softening_threshold", 0.15))
        min_age = float(consolidation.get("softening_min_age_hours", 24))
    except (TypeError, ValueError):
        rate, threshold, min_age = 0.01, 0.15, 24.0
    if rate <= 0 or threshold <= 0:
        return min_age
    if threshold > RECENCY_FLOOR:
        crossing = (
            0.0 if threshold >= DEFAULT_ACCESSIBILITY
            else math.log(DEFAULT_ACCESSIBILITY / threshold) / rate
        )
    else:
        held = RECENCY_FLOOR_HOURS + math.log(RECENCY_FLOOR / threshold) / rate
        caught_up = max(
            float(RECENCY_FLOOR_HOURS), math.log(DEFAULT_ACCESSIBILITY / threshold) / rate,
        )
        crossing = min(held, caught_up)
    return max(crossing, min_age)


_WORD_QUESTION = re.compile(r'^You keep returning to "[^"]+" \(\d+ memor(?:y|ies)\)\. Is that a belief you now hold\?.*\[theme:[^\]]+\]', re.S)

# An idea the agent keeps returning to: its own impact lines (what a capture
# changed in how it understands things), grouped by meaning, across sessions
# and days. Calibrated on 2026-10-04 on the maintainer's store (101 signed
# impact lines, all-MiniLM-L6-v2): pairs at or above the 99th percentile of
# all pairwise similarities (0.454) were the same idea, and groups whose mean
# similarity reached the 98th (0.408) held together; percentiles keep the rule
# for any embedding model. A word that recurs is not an idea that returns.
_EVIDENCE_MARKER = re.compile(r"\[evidence:([A-Za-z0-9_,]+)\]")
_IDEA_MIN = 3                # memories, sessions and days an idea must return across
_IDEA_WINDOW_DAYS = 60
_IDEA_EVERY_HOURS = 24
_IDEA_EXPIRES_DAYS = 14
_IDEA_MIN_CANDIDATES = 30
_IDEA_PURE_PYTHON_CAP = 200  # without numpy, only the newest this many are compared
_IDEA_SIMILAR_PCT = 99.0
_IDEA_COHESION_PCT = 98.0
_IDEA_FLOOR = 0.30
_IDEAS_KEPT = 3              # ideas found, kept for the waking note


def _idea_similarities(values: list[list[float]]) -> tuple[Any, float, float]:
    """Every pair's cosine similarity, and the _IDEA_SIMILAR_PCT and
    _IDEA_COHESION_PCT percentiles of the pairs (each pair once, linear
    interpolation), before the floor. With numpy when it imports; the same
    rule in pure Python otherwise."""
    try:
        import numpy as np
    except ImportError:
        np = None
    count = len(values)
    if np is not None:
        matrix = np.asarray(values, dtype=float)
        matrix = matrix / np.linalg.norm(matrix, axis=1)[:, None]
        similarities = matrix @ matrix.T
        pairs = similarities[np.triu_indices(count, k=1)]
        similar = float(np.percentile(pairs, _IDEA_SIMILAR_PCT))
        cohesive = float(np.percentile(pairs, _IDEA_COHESION_PCT))
    else:
        norms = [math.sqrt(sum(value * value for value in vector)) for vector in values]
        similarities = [[sum(a * b for a, b in zip(left, right)) / (norms[i] * norms[j])
                         for j, right in enumerate(values)] for i, left in enumerate(values)]
        pairs = sorted(similarities[i][j] for i in range(count) for j in range(i + 1, count))

        def percentile(percent: float) -> float:
            position = (len(pairs) - 1) * percent / 100.0
            lower = math.floor(position)
            upper = math.ceil(position)
            return pairs[lower] + (pairs[upper] - pairs[lower]) * (position - lower)

        similar = percentile(_IDEA_SIMILAR_PCT)
        cohesive = percentile(_IDEA_COHESION_PCT)
    return similarities, similar, cohesive


# The marker a reaffirmation carries: which belief it asks about.
_BELIEF_MARKER = re.compile(r"\[belief:(belief_[A-Za-z0-9]+)\]")

# A belief the agent has not held to (formed or reaffirmed) for this many of
# its lived days may be put to it again: still true? Never more often than that.
_REAFFIRM_AFTER_DAYS = 30

# What the agent can decide about each kind of question: mnemos_reflect's
# verdict. The verdict alone decides what happens. The words are kept as
# written and never read for a yes or a no: "Now more than ever" once retired
# a belief because it starts with "no".
_VERDICTS: dict[str, tuple[str, ...]] = {
    "belief": ("hold", "decline", "not_now"),
    "reaffirm": ("hold", "decline", "retire", "not_now"),
    "impact": ("answer", "skip"),
    "lesson": ("answer", "skip"),
    "fact": ("still_true", "changed", "no_longer_true", "unsure"),
}
VERDICTS = frozenset(v for verdicts in _VERDICTS.values() for v in verdicts)

# The contradiction question is retired (RETIRED_REFLECTION_KINDS): maintenance
# no longer asks whether a memory that surprised the agent contradicts an
# earlier one. An agent may still answer one it was shown before, with the
# verdicts it took, and is told so plainly. A memory that is wrong is corrected
# with mnemos_correct, which also names the notes that still say the old thing.
_RETIRED_KINDS = frozenset(RETIRED_REFLECTION_KINDS)
_RETIRED_VERDICTS = frozenset({"contradicts", "compatible"})
_RETIRED_QUESTION = "Mnemos no longer asks whether a memory contradicts an earlier one"
_RETIRED_FIX = "If a memory is wrong, correct it with mnemos_correct."

# The questions whose words are themselves the answer asked for: what one
# memory changed or taught, which land on that memory. Without a verdict these
# are answered, and every other kind stays open. Code older than the store
# answers only these: a whitelist, so a kind newer code adds is left open,
# never spent.
_ANSWERED_BY_WORDS = frozenset({"impact", "lesson"})

# What one version of a model can make of what another believes, where each
# holds its own beliefs, and the fewest words that can say a belief.
_DIFFER = (
    "If you see it differently, give verdict differ with what you see instead, "
    "and each of you wakes to the other's."
)
_TAKE_UP = (
    "If it's true for you too, give verdict hold with the belief in your own words, "
    f"and it becomes one of yours. {_DIFFER}"
)
_NOT_HELD = f"You don't hold it, and won't unless you say it in your own words. {_DIFFER}"
_BELIEF_WORDS = 4

# What each verdict does, told back to the agent when a question needs one.
_VERDICT_HELP = {
    "belief": (
        "hold (your words become a belief you hold), decline (it is not one) "
        "or not_now (ask again later)"
    ),
    "reaffirm": (
        "hold (it still holds), retire (you no longer hold it), decline "
        "(leave it as it is) or not_now (ask again later)"
    ),
    "impact": "answer (your words become what it meant) or skip (nothing true comes)",
    "lesson": "answer (your words become what it taught) or skip (nothing true comes)",
    "fact": (
        "still_true (you know it holds; it's woken as if recalled), changed "
        "(correct it with mnemos_correct), no_longer_true (it's let go) or "
        "unsure (you can't tell; it's left as it is)"
    ),
}
_VERDICT_GUIDE = (
    "Is it a belief you hold: hold, decline or not_now. Still true: hold, "
    "retire, decline or not_now. A fading fact: still_true, changed, "
    "no_longer_true or unsure. A lesson or what a memory changed: answer or skip."
)


def _question_kind(ask: Mapping[str, Any]) -> str:
    """What an ask asks. A belief ask naming a belief it asks about again
    (``[belief:<id>]``) is a reaffirmation, whatever kind it was filed under:
    until the queue had its own kind for them, reaffirmations were 'belief'."""
    kind = str(ask.get("kind") or "")
    if kind == "belief" and _BELIEF_MARKER.search(ask.get("prompt") or ""):
        return "reaffirm"
    return kind


def verdict_call_lines(ask: Mapping[str, Any]) -> list[str] | None:
    """How to answer a question that takes a verdict: the call, then its verdicts.

    Both packet builders show these (the runtime's and the session-start
    hook's), so an agent copying the call gives the verdict that decides the
    question: answered without one, a belief question forms nothing. None for
    a question whose words are the answer (impact, lesson) or of a kind this
    code does not ask; those keep their own template.
    """
    kind = _question_kind(ask)
    verdicts = _VERDICTS.get(kind)
    if verdicts is None or kind in _ANSWERED_BY_WORDS:
        return None
    named = ", ".join(verdicts[:-1]) + f" or {verdicts[-1]}"
    return [
        f'mnemos_reflect(target_id="{ask["target_id"]}", text="…", verdict="…")',
        f"verdict: {named}",
    ]


def _moment(timestamp: str | None) -> datetime | None:
    """An ISO timestamp as an aware datetime, or None when unreadable."""
    try:
        moment = datetime.fromisoformat(timestamp or "")
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _has_query_overlap(query: str, text: str) -> bool:
    """Whether ``text`` shares a word with a query that names nothing: one made
    only of common words, whose words are then all it has (as the search
    keeps them)."""
    terms = {word.lower() for word in fts_words(query)}
    if not terms:
        return True
    return bool(terms & {word.lower() for word in fts_words(text)})


def _named_terms(text: str) -> set[str]:
    """What a query or a note names: its meaningful words. The one list of
    common words (``store.fts``) leaves out the words every note here shares
    ("memory", "note", "continuity"), as recall's search does."""
    return meaningful_words(text)


# Words that say what to do with a note, not which note it is: "forget the
# zeppelin schedule" names the zeppelin schedule.
_CORRECTION_VERBS = frozenset(
    "forget archive remove delete update supersede replace correct correction".split()
)

# The actions that make mnemos_correct forget what it names, rather than
# replace it: the note and its memory are archived, and nothing is written.
_FORGET_ACTIONS = frozenset({"forget", "archive", "remove", "delete"})

# The actions that mark a memory standing (how the human wants the agent to
# work in every session), or unmark it, by its id. They change the mark and its
# signature and nothing else: no words, no version, no pair.
_MARK_STANDING = "mark_standing"
_STANDING_ACTIONS = frozenset({_MARK_STANDING, "unmark_standing"})

# What an id an agent gives may come wrapped in: recall shows ``id=engram_...``,
# and a model passes it on in backticks, quotes or brackets as often as bare.
# And the words a model fills an optional id with when it has none.
_ID_WRAPPING = " \t\r\n`'\"[](){}<>,.;"
_ID_LABEL = re.compile(r"^id\s*[=:]\s*", re.IGNORECASE)
_NO_ID = frozenset({"none", "null", "nil", "n/a", "na", "undefined", "unknown", "-", "--"})


def _archived_by_replacement(reason: str) -> bool:
    """Older writers record the correction action even without a successor link."""
    if not reason.startswith("simple_correction_"):
        return False
    action = reason.removeprefix("simple_correction_")
    return bool(action) and action not in _FORGET_ACTIONS


def _let_go(reason: str) -> bool:
    """Whether a memory was put away because someone forgot it: it neither
    faded there nor was replaced by a correction."""
    return bool(reason) and reason not in RECALLABLE_ARCHIVE_REASONS and not _archived_by_replacement(reason)


def _id_named(text: str) -> str:
    """The id an agent gave, bare, and ``""`` for a word that says there is
    none: that is what leaving the id out is, not an id nothing has."""
    named = _ID_LABEL.sub("", (text or "").strip(_ID_WRAPPING)).strip(_ID_WRAPPING)
    return "" if named.lower() in _NO_ID else named


def _named_by(query: str, text: str) -> int:
    """How many of a correction query's meaningful words a note or memory holds,
    when that is enough for the query to name it: at least half of them, and two
    when the query has two or more. 0 when the query does not name it."""
    wanted = _named_terms(query) - _CORRECTION_VERBS
    if not wanted:
        return 0
    shared = len(wanted & _named_terms(text))
    return shared if shared >= max(min(2, len(wanted)), (len(wanted) + 1) // 2) else 0


def _named_matches(query: str, candidates: list[Any], text_of: Any) -> list[Any]:
    """The candidates a correction query names, closest first: the most of its
    words shared, then in the order the search ranked them."""
    named = [(_named_by(query, text_of(item)), rank, item) for rank, item in enumerate(candidates)]
    return [item for shared, _rank, item in sorted(named, key=lambda n: (-n[0], n[1])) if shared]


def _filter_continuity(query: str, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not query.strip():
        return entries
    # A note is shown when it shares a word that means something in the query;
    # sharing "her" or "for" put unrelated notes beside the ones asked about.
    terms = _named_terms(query)
    return [
        entry for entry in entries
        if (terms & _named_terms(entry.get("content", "")) if terms
            else _has_query_overlap(query, entry.get("content", "")))
        or float(entry.get("score", 0.0)) >= 0.55
    ]


def _notice_when_older(method: Any) -> Any:
    """End a tool's result with OLDER_CODE_MESSAGE while this code is older
    than the store.

    The agent inside a stale session is the only one who can see it is stale,
    and it reads tool results, not the health card. Only the outermost call
    adds the line (correct can capture), and when the code is current the
    result is returned exactly as the method built it.
    """

    @functools.wraps(method)
    def wrapper(self: "MnemosRuntime", *args: Any, **kwargs: Any) -> Any:
        self._notice_depth += 1
        try:
            result = method(self, *args, **kwargs)
        finally:
            self._notice_depth -= 1
        if self._notice_depth == 0 and isinstance(result, str) and self._stale():
            result = f"{result}\n{OLDER_CODE_MESSAGE}"
        return result

    return wrapper


def _traced(tool: str) -> Any:
    """Record one ``memory_trace`` row for each tool call: the ids it showed or
    returned and the ids it wrote, and who made the call.

    Only the outermost call records one (a correction can capture, a capture
    runs maintenance), and whatever the inner calls read or write goes on that
    row. A call that ended before it opened the store records nothing, so
    asking never creates a store. See ``MnemosRuntime._record_trace``.
    """

    def decorate(method: Any) -> Any:
        @functools.wraps(method)
        def wrapper(self: "MnemosRuntime", *args: Any, **kwargs: Any) -> Any:
            if self._trace is not None:
                return method(self, *args, **kwargs)
            self._trace = {"read": [], "written": [], "author": None}
            try:
                return method(self, *args, **kwargs)
            finally:
                trace, self._trace = self._trace, None
                if not trace.get("discard"):
                    self._record_trace(tool, trace)

        return wrapper

    return decorate



# A reflection's reply when the memory took the words and its note did not
# (_carry_reflection_into_note).
_NOTE_NOT_CARRIED_LINE = (
    "  Its note could not be updated, so the next session's packet may not "
    "show this yet. The memory holds it.\n"
)

class MnemosRuntime:
    """High-level continuity interface used by simple MCP mode and tests."""

    def __init__(
        self,
        *,
        db_path: str | None = None,
        agent_id: str | None = None,
        person_id: str | None = None,
        project_scope: str | None = None,
        use_dedicated_model: bool = True,
        read_only: bool = False,
        marks_lived: bool = True,
        harness: str = "",
        conversation: str = "",
        host_manages_install: bool = False,
        workdir: str | None = None,
        upkeep_waits: bool = False,
        open_shared_store: Callable[[], tuple[EngramStore, EmbeddingIndex | None]] | None = None,
    ) -> None:
        # Which agent this runtime serves, when its host says so (the Hermes
        # provider does), and the name an MCP client gave in its handshake
        # (``mnemos_context`` sets it). The first session's setup part reads
        # them (``_setup_part``).
        self.harness = harness
        self.client_name = ""
        # Whether the host installed Mnemos itself (Hermes's plugin catalog),
        # into an environment it rebuilds when it updates and deletes when the
        # plugin is removed. Then the first session offers nothing scheduled
        # outside the host: a job would run the copy of Mnemos in that
        # environment, and outlive it.
        self.host_manages_install = host_manages_install
        # Which conversation this runtime serves, when its host says so. One
        # Hermes gateway runs every topic in one process, a runtime for each,
        # so the environment can't say (``_note_session``).
        self.conversation = conversation
        # The folder the session works in, when its host says so: Hermes names
        # the person's (``""`` for a chat with none), while its gateway runs in
        # Hermes's own install folder. ``None``: this process's own folder.
        self._host_workdir = workdir
        self.scope = resolve_scope(
            db_path=db_path,
            agent_id=agent_id,
            person_id=person_id,
            project_scope=project_scope,
        )
        # A read-only runtime inspects an existing store and cannot change it
        # (`mnemos doctor`). Anything that would write raises instead.
        self._read_only = read_only
        self._open_shared_store = open_shared_store
        self._owns_embedding_index = True
        # Whether this runtime's tool calls are the agent living, and count its
        # day (see consolidation/lived.py). A person at the command line isn't.
        self._marks_lived = marks_lived
        # How many rows the last recall showed (``_recall_own``), for a host
        # that tells the person what came up (Hermes's recall line).
        self.last_recall_rows = 0
        self._store: EngramStore | None = None
        self._encoder: Encoder | None = None
        self._retriever: ReactiveRetriever | None = None
        self._embedding_index: EmbeddingIndex | None = None
        self._llm_client: Any | None = None
        self._use_dedicated_model = use_dedicated_model
        self._agent_model_hint: str | None = None
        # The model that introduced itself in this session, if one did, and
        # the name it goes by. Kept per runtime, not per scope: several models
        # can share one scope, and the last introduction must not sign every
        # other model's notes.
        self._session_author = ""
        self._session_name = ""
        self._session_id: int | None = None
        self.last_dream_note_id: str | None = None
        self.last_dream_narrative: str | None = None
        self._host_mutation_active = False
        # How deep this runtime is in tool calls, so only the outermost one
        # ends its result with the older-code notice.
        self._notice_depth = 0
        # What the tool call under way has read and written, for its
        # memory_trace row (see _traced); None between calls.
        self._trace: dict[str, Any] | None = None
        # Whether this runtime runs automatic maintenance in the call that asks
        # for it: the background process's own runtime does (see maintain).
        self._upkeep_inline = False
        # The token of the last claim on this scope's maintenance this runtime
        # took (claim_upkeep), which alone gives it up.
        self._upkeep_token = ""
        # Whether this runtime's automatic maintenance waits: in a host's run
        # that nobody is in (a Hermes scheduled job) the agent's tool calls
        # keep what they say to keep, and the cycle a save would be followed
        # by (fading, linking, lessons, across the whole memory) is left to a
        # conversation. ``maintain`` asked for by name still runs.
        self._upkeep_waits = upkeep_waits

    @property
    def db_path(self) -> Path:
        return Path(self.scope.db_path).expanduser()

    @property
    def has_dedicated_model(self) -> bool:
        self._ensure_init()
        return self._llm_client is not None

    def repair_softening(self, dry_run: bool = False) -> int:
        """Restore memories an earlier version truncated without a model.

        Returns how many were restored, or would be when ``dry_run``. A store
        that does not exist yet has nothing to repair and must not be brought
        into existence by the asking — `doctor` calls this, and a check that
        creates the thing it is checking reports health about itself.
        """
        if not self.db_path.exists():
            return 0
        self._ensure_init()
        assert self._store is not None
        from .consolidation.softening import repair_rule_based_softening

        return repair_rule_based_softening(
            self._store, agent_id=self.scope.agent_id, dry_run=dry_run
        )

    def legacy_counts(self) -> dict[str, int]:
        """How much of this agent's memory the scope migration left unplaced.

        Read-only, and never creates a store. Archived rows are counted
        apart: recall would skip them anyway.
        """
        if not self.db_path.exists():
            return _tally_legacy([])
        self._ensure_init()
        assert self._store is not None
        return _tally_legacy(self._store.unscoped_engrams(self.scope.agent_id))

    def adopt_legacy(
        self,
        *,
        include: tuple[str, ...] = LEGACY_DEFAULT_INCLUDE,
        write: bool = False,
        scope_confirmed: bool = False,
    ) -> dict[str, Any]:
        """Plan, and with ``write`` apply, the return of quarantined memories.

        The v6 migration left every legacy engram it could not tie to one
        continuity scope without a person or project, where no scoped read
        reaches it. That quarantine is the safe default and stays one: this
        moves the chosen classes into the current scope only when a human
        asks, after a verified backup.

        It will not choose between people. When this agent holds memory for
        anyone other than the target person, the caller must confirm the
        target was named explicitly (``scope_confirmed``) or nothing moves.
        A store that does not exist is reported, never created.
        """
        plan: dict[str, Any] = {
            "target": (self.scope.agent_id, self.scope.person_id, self.scope.project_scope),
            "exists": self.db_path.exists(),
            "include": tuple(include),
            "counts": {},
            "selected": [],
            "other_scopes": [],
            "refused": None,
            "adopted": 0,
            "backup": None,
        }
        if not plan["exists"]:
            return plan
        self._ensure_init()
        assert self._store is not None

        rows = self._store.unscoped_engrams(self.scope.agent_id)
        plan["counts"] = _tally_legacy(rows)
        plan["selected"] = [
            row for row in rows
            if row["state"] != "archived" and row["class"] in include
        ]
        target = (self.scope.person_id, self.scope.project_scope)
        scopes = self._store.engram_scopes_in_use(self.scope.agent_id)
        plan["other_scopes"] = sorted(scope for scope in scopes if scope != target)
        people = {person for person, _ in scopes} | {self.scope.person_id}
        if not write or not plan["selected"]:
            return plan
        if len(people) > 1 and not scope_confirmed:
            others = ", ".join(sorted(people - {self.scope.person_id}))
            plan["refused"] = (
                f"This agent also holds memory for: {others}. Mnemos will not guess "
                "whose these are. Name the target with --person-id and --project-scope."
            )
            return plan

        from .backup import create_backup

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        destination = (
            self.db_path.parent / "backups"
            / f"{self.db_path.stem}.pre-adopt-legacy-{stamp}.db"
        )
        backup = create_backup(
            self.db_path, destination, source_connection=self._store._get_conn()
        )
        plan["backup"] = backup["path"]
        plan["adopted"] = self._store.adopt_unscoped_engrams(
            [row["id"] for row in plan["selected"]],
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
        )
        return plan

    def repair_lessons(self, *, write: bool = False) -> dict[str, Any]:
        """Plan, and with ``write`` apply, the removal of lesson links filed wrong.

        Until softening checked that a lesson says what a memory taught, the
        first lesson sharing any word was taken as the same lesson, and
        memories carrying placeholder impacts were filed under placeholder
        lessons. On a real store that was 451 of 631 distilled_into links.
        They still carry recall's light at the weight of real evidence.

        This lists them. It removes them only when a human asks, after a
        verified backup. Lessons themselves are left alone. A memory whose link
        goes is filed again, correctly, the next time it fades.
        """
        plan: dict[str, Any] = {
            "target": (self.scope.agent_id, self.scope.person_id, self.scope.project_scope),
            "exists": self.db_path.exists(),
            "links": 0,
            "misfiled": [],
            "removed": 0,
            "backup": None,
        }
        if not plan["exists"]:
            return plan
        self._ensure_init()
        assert self._store is not None
        from .consolidation.softening import find_misfiled_distillations

        plan["links"] = self._store._get_conn().execute(
            "SELECT count(*) FROM connections c JOIN engrams s ON s.id = c.source_id "
            "WHERE c.relation = 'distilled_into' AND s.owner_agent_id = ? "
            "AND s.person_id = ? AND s.project_scope = ?",
            (self.scope.agent_id, self.scope.person_id, self.scope.project_scope),
        ).fetchone()[0]
        plan["misfiled"] = find_misfiled_distillations(
            self._store, self.scope.agent_id, self.scope.person_id, self.scope.project_scope,
        )
        if not write or not plan["misfiled"]:
            return plan

        from .backup import create_backup

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        destination = (
            self.db_path.parent / "backups"
            / f"{self.db_path.stem}.pre-repair-lessons-{stamp}.db"
        )
        backup = create_backup(
            self.db_path, destination, source_connection=self._store._get_conn()
        )
        plan["backup"] = backup["path"]
        plan["removed"] = self._store.remove_connections([
            (item["source_id"], item["target_id"], "distilled_into") for item in plan["misfiled"]
        ])
        return plan

    def repair_min_code_version(
        self, *, set_to: int | None = None, write: bool = False
    ) -> dict[str, Any]:
        """Show, and with ``set_to`` and ``write`` change, the store's minimum.

        Opening a store only ever raises its minimum code version. When code
        newer than what is installed raised it (an unmerged checkout, another
        install), every session here stops maintaining the store and
        restarting does not help. This is the way back, and only a human runs
        it: without ``write`` nothing changes, and a verified backup comes
        before any change. It never sets the minimum below 1.
        """
        if set_to is not None and set_to < 1:
            raise ValueError("The minimum code version is 1 or more.")
        plan: dict[str, Any] = {
            "db_path": str(self.db_path),
            "exists": self.db_path.exists(),
            "running": MAINTENANCE_CODE_VERSION,
            "store_minimum": None,
            "set_to": set_to,
            "changed": False,
            "backup": None,
        }
        if not plan["exists"]:
            return plan
        # Read it as the store holds it now. Opening the store for writing
        # records this code's version first, which would hide the value a
        # human is deciding about.
        peek = ReadOnlyEngramStore(self.db_path)
        try:
            plan["store_minimum"] = peek.min_code_version()
        finally:
            peek.close()
        if not write or set_to is None or set_to == plan["store_minimum"]:
            return plan

        from .backup import create_backup

        # The backup comes first, read through a read-only connection, so it
        # is the store exactly as the human found it. Opening the store for
        # writing records this code's version and can migrate the schema.
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        destination = (
            self.db_path.parent / "backups"
            / f"{self.db_path.stem}.pre-repair-min-code-version-{stamp}.db"
        )
        source = sqlite3.connect(f"{self.db_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            backup = create_backup(self.db_path, destination, source_connection=source)
        finally:
            source.close()
        plan["backup"] = backup["path"]

        self._ensure_init()
        assert self._store is not None
        self._store.set_min_code_version(set_to)
        plan["changed"] = True
        return plan

    def repair_keyword_contradictions(self, *, write: bool = False) -> dict[str, Any]:
        """Show, and with ``write`` undo, what the removed keyword check wrote.

        Without a model, encoding used to lower a belief by 0.05 and link the
        new memory as contradicting the belief's evidence whenever the two
        shared a word and the memory held a negation ("not" also matched
        "note"). Nothing had judged those. This finds them by the check's own
        signatures (see ``find_keyword_contradictions``), for this agent,
        across its scopes.

        A dry run reads the store read-only and changes nothing. With
        ``write``, a verified backup of the store as found comes first; then,
        in one transaction, the check's links go and each active belief it
        lowered gets back exactly what those revisions took, recorded as a
        new revision that says so. History is never deleted, and revisions
        with any other reason stand. A second run finds nothing. Code older
        than the store refuses to write.
        """
        plan: dict[str, Any] = {
            "agent_id": self.scope.agent_id,
            "db_path": str(self.db_path),
            "exists": self.db_path.exists(),
            "older_than_store": False,
            "found": None,
            "removed": 0,
            "restored": 0,
            "backup": None,
        }
        if not plan["exists"]:
            return plan
        from .encoding.encoder import (
            KEYWORD_CONTRADICTIONS_RESTORED,
            find_keyword_contradictions,
        )

        peek = ReadOnlyEngramStore(self.db_path)
        try:
            minimum = peek.min_code_version()
            plan["found"] = find_keyword_contradictions(peek, self.scope.agent_id)
        finally:
            peek.close()
        plan["older_than_store"] = minimum is not None and minimum > MAINTENANCE_CODE_VERSION
        found = plan["found"]
        if not write or plan["older_than_store"] or not (found["links"] or found["beliefs"]):
            return plan

        from .backup import create_backup

        # The backup is the store exactly as the human found it: read through
        # a read-only connection, before opening for writing migrates the
        # schema or records this code's version.
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        destination = (
            self.db_path.parent / "backups"
            / f"{self.db_path.stem}.pre-repair-keyword-contradictions-{stamp}.db"
        )
        source = sqlite3.connect(f"{self.db_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            backup = create_backup(self.db_path, destination, source_connection=source)
        finally:
            source.close()
        plan["backup"] = backup["path"]

        self._ensure_init()
        assert self._store is not None
        if self._older_than_store() is not None:
            plan["older_than_store"] = True
            return plan
        # Found again under the writer: the store may have moved on since.
        found = plan["found"] = find_keyword_contradictions(self._store, self.scope.agent_id)
        with self._store.transaction():
            plan["removed"] = self._store.remove_connections([
                (link["source_id"], link["target_id"], "contradicts")
                for link in found["links"]
            ])
            for item in found["beliefs"]:
                belief = self._store.get_belief(item["belief_id"])
                if belief is None:
                    continue
                count = item["revisions"]
                belief.revise(
                    item["after"],
                    f"{KEYWORD_CONTRADICTIONS_RESTORED}undid {count} "
                    f"revision{'s' if count != 1 else ''} "
                    f"(-{item['lowered']:.2f} in all) written by the no-model "
                    "keyword-and-negation check, which lowered a belief whenever "
                    "a note shared a word with it and held a negation. Nothing "
                    "had judged them.",
                )
                self._store.save_belief(belief)
                plan["restored"] += 1
        return plan

    def repair_versions(self, *, write: bool = False) -> dict[str, Any]:
        """Show, and with ``write`` remove, version rows that repeat the one
        before them.

        Every return used to append a full snapshot of the memory to its
        history, although a return changes nothing a version records. This
        finds those copies (``EngramStore.duplicate_versions``) across the
        whole store: rows a return wrote that equal the row just before them.
        The first row of every run stays, and so does every row written for
        another reason, so every state the history recorded is kept.

        A dry run reads the store read-only and changes nothing. With
        ``write``, a verified backup of the store as found comes first; then,
        in one transaction, the copies go and nothing else changes. A second
        run finds nothing. Code older than the store refuses to write.
        """
        plan: dict[str, Any] = {
            "db_path": str(self.db_path),
            "exists": self.db_path.exists(),
            "older_than_store": False,
            "found": None,
            "removed": 0,
            "backup": None,
        }
        if not plan["exists"]:
            return plan

        peek = ReadOnlyEngramStore(self.db_path)
        try:
            minimum = peek.min_code_version()
            plan["found"] = peek.duplicate_versions()
        finally:
            peek.close()
        plan["older_than_store"] = minimum is not None and minimum > MAINTENANCE_CODE_VERSION
        if not write or plan["older_than_store"] or not plan["found"]["duplicates"]:
            return plan

        from .backup import create_backup

        # The backup is the store exactly as the human found it: read through
        # a read-only connection, before opening for writing migrates the
        # schema or records this code's version.
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        destination = (
            self.db_path.parent / "backups"
            / f"{self.db_path.stem}.pre-repair-versions-{stamp}.db"
        )
        source = sqlite3.connect(f"{self.db_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            backup = create_backup(self.db_path, destination, source_connection=source)
        finally:
            source.close()
        plan["backup"] = backup["path"]

        self._ensure_init()
        assert self._store is not None
        if self._older_than_store() is not None:
            plan["older_than_store"] = True
            return plan
        # Found again under the writer: the store may have moved on since.
        with self._store.transaction():
            found = plan["found"] = self._store.duplicate_versions()
            plan["removed"] = self._store.remove_versions(found["duplicates"])
        return plan

    def repair_quarantine_tool_written(
        self, *, write: bool = False, undo: bool = False,
    ) -> dict[str, Any]:
        """Show, and with ``write`` move, the memories in this scope a tool
        wrote, into the legacy quarantine; or with ``undo``, back out of it.

        A tool's words (``author_kind`` 'tool': on a real store, the transcript
        indexer's model's output and the lessons copied from it) sat in scope
        beside the agent's own, where recall and the packet reached them. This
        moves them where the v6 scope migration left the rows it could not
        place: without a person or project, out of every scoped read, with
        their words, links and history intact. A default adoption leaves them.
        ``undo`` returns exactly the memories this moved out of this scope
        (the store records where each came from); ``mnemos adopt-legacy
        --include indexer`` brings them back with all the other tool-written
        memories the quarantine holds.

        A dry run reads the store read-only and changes nothing, and works on
        a store not yet migrated to record authorship (the migration's own rule
        decides then). With ``write``, a verified backup of the store as found
        comes first; then, in one transaction, they move. Archived memories
        stay where they are, as does one a continuity note points at (opening
        the store would give it back its note's scope). A second run finds
        nothing. Only a human runs it, and code older than the store refuses.
        """
        plan: dict[str, Any] = {
            "target": (self.scope.agent_id, self.scope.person_id, self.scope.project_scope),
            "db_path": str(self.db_path),
            "exists": self.db_path.exists(),
            "undo": undo,
            "older_than_store": False,
            "found": [],
            "movable": [],
            "moved": 0,
            "backup": None,
        }
        if not plan["exists"]:
            return plan
        scope = {
            "agent_id": self.scope.agent_id,
            "person_id": self.scope.person_id,
            "project_scope": self.scope.project_scope,
        }

        def movable(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [row for row in rows if row["state"] != "archived" and not row["linked"]]

        def find(store: EngramStore) -> list[dict[str, Any]]:
            if not undo:
                return store.tool_written_engrams(**scope)
            # What this repair moved out of this scope and is still without one.
            here = [scope["agent_id"], scope["person_id"], scope["project_scope"]]
            moved_here = {
                engram_id for engram_id, came_from in store.quarantined_tool_written().items()
                if came_from == here
            }
            return [
                {"id": row["id"], "state": row["state"], "content": row["content"],
                 "linked": False}
                for row in store.unscoped_engrams(scope["agent_id"])
                if row["id"] in moved_here
            ]

        peek = ReadOnlyEngramStore(self.db_path)
        try:
            minimum = peek.min_code_version()
            plan["found"] = find(peek)
        finally:
            peek.close()
        plan["movable"] = movable(plan["found"])
        plan["older_than_store"] = minimum is not None and minimum > MAINTENANCE_CODE_VERSION
        if not write or plan["older_than_store"] or not plan["movable"]:
            return plan

        from .backup import create_backup

        # The backup is the store exactly as the human found it: read through
        # a read-only connection, before opening for writing migrates the
        # schema or records this code's version.
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        destination = (
            self.db_path.parent / "backups"
            / f"{self.db_path.stem}.pre-{'un' if undo else ''}quarantine-tool-written-{stamp}.db"
        )
        source = sqlite3.connect(f"{self.db_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            backup = create_backup(self.db_path, destination, source_connection=source)
        finally:
            source.close()
        plan["backup"] = backup["path"]

        self._ensure_init()
        assert self._store is not None
        if self._older_than_store() is not None:
            plan["older_than_store"] = True
            return plan
        # Found again under the writer: the store may have moved on since.
        with self._store.transaction():
            plan["found"] = find(self._store)
            plan["movable"] = movable(plan["found"])
            ids = [row["id"] for row in plan["movable"]]
            plan["moved"] = (
                self._store.unquarantine_engrams(ids) if undo
                else self._store.quarantine_engrams(ids, **scope)
            )
        return plan

    # ── The live clean-ups ──
    #
    # Five repairs of what older code left in a store: split notes, stale
    # archive rows, vectors from models this Mnemos does not use, the
    # server's placeholder meanings, and words a model-less softening cut.
    # Each has the shape of repair-versions: a
    # dry run reads the store read-only and changes nothing; with ``write``, a
    # verified backup of the store as found comes first, then everything is
    # found again under the writer and changed in one transaction, so a
    # second run finds nothing. Only a human runs them, and code older than
    # the store refuses to write.

    # What a split-notes repair records as the reason a memory's words changed.
    SPLIT_NOTES_VERSION_REASON = "repair_split_notes"
    # And a faded-words repair: its version keeps the cut words.
    FADED_WORDS_VERSION_REASON = "repair_faded_words"
    # The placeholder meanings placeholder-impacts empties: every phrase the
    # server wrote where the agent's meaning goes (``TEMPLATED_IMPACTS``): the
    # two a correction wrote until code version 10, the one promotion writes,
    # and the older capture path's.
    PLACEHOLDER_IMPACTS_EMPTIED = tuple(sorted(TEMPLATED_IMPACTS))

    def _run_repair(
        self,
        name: str,
        plan: dict[str, Any],
        *,
        write: bool,
        find: Any,
        todo: Any,
        apply: Any,
    ) -> dict[str, Any]:
        """Run one clean-up in the shape they share (see above).

        ``find(store)`` reads what there is to repair, from the read-only
        store or the writer, and ``todo(found)`` says whether that is
        anything. ``apply(store, found)`` changes it inside the transaction
        and returns what it did, kept as ``plan["done"]``. The backup is
        named for ``name``.
        """
        if not plan["exists"]:
            return plan
        peek = ReadOnlyEngramStore(self.db_path)
        try:
            minimum = peek.min_code_version()
            plan["found"] = find(peek)
        finally:
            peek.close()
        plan["older_than_store"] = minimum is not None and minimum > MAINTENANCE_CODE_VERSION
        if not write or plan["older_than_store"] or not todo(plan["found"]):
            return plan

        from .backup import create_backup

        # The backup is the store exactly as the human found it: read through
        # a read-only connection, before opening for writing migrates the
        # schema or records this code's version.
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        destination = (
            self.db_path.parent / "backups"
            / f"{self.db_path.stem}.pre-repair-{name}-{stamp}.db"
        )
        source = sqlite3.connect(f"{self.db_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            backup = create_backup(self.db_path, destination, source_connection=source)
        finally:
            source.close()
        plan["backup"] = backup["path"]

        self._ensure_init()
        assert self._store is not None
        if self._older_than_store() is not None:
            plan["older_than_store"] = True
            return plan
        # Found again under the writer: the store may have moved on since.
        with self._store.transaction():
            plan["found"] = find(self._store)
            if todo(plan["found"]):
                plan["done"] = apply(self._store, plan["found"])
        return plan

    @staticmethod
    def _tables(store: EngramStore) -> set[str]:
        return {
            row[0] for row in store._get_conn().execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }

    @staticmethod
    def _plain(text: str | None) -> str:
        """Words compared as words: case kept, spacing ignored."""
        return " ".join((text or "").split())

    @staticmethod
    def _json(value: str | None, default: Any) -> Any:
        """A JSON column's value, or ``default`` when it is empty, unreadable
        or not of the same type."""
        try:
            decoded = json.loads(value) if value else default
        except (TypeError, ValueError):
            return default
        return decoded if isinstance(decoded, type(default)) else default

    @staticmethod
    def _memory_words(content: str | None) -> str:
        """A memory's own words: without the context a capture adds after them."""
        return (content or "").split(_CAPTURE_CONTEXT, 1)[0].strip()

    def repair_split_notes(self, *, write: bool = False) -> dict[str, Any]:
        """Show, and with ``write`` join again, the notes in this scope that
        code before one-capture-one-object left apart from their memories
        (see ``_split_notes_in``).

        The agent's newest words win, and changes go through history, so
        both sets of words are kept. A memory corrected through its note
        takes the note's words, with a version keeping the words it had,
        signed by whoever wrote the note's. A note left over a memory a
        correction replaced moves to the replacement and takes its words; its
        revision trail keeps the words it had, and the correction's lineage
        (a supersedes link, both memories naming each other) is recorded as a
        correction records it now, so the old memory's id reaches the pair in
        use. Words that changed leave their vectors behind: the memory or note
        waits for the meaning index and is never found by its old meaning.
        """
        plan: dict[str, Any] = {
            "target": (self.scope.agent_id, self.scope.person_id, self.scope.project_scope),
            "db_path": str(self.db_path),
            "exists": self.db_path.exists(),
            "older_than_store": False,
            "found": None,
            "done": None,
            "backup": None,
        }
        scope = self._scope_args()
        now = datetime.now(timezone.utc).isoformat()

        def apply(store: EngramStore, found: dict[str, Any]) -> dict[str, int]:
            conn = store._get_conn()
            tables = self._tables(store)
            for item in found["ahead"]:
                memory_id, words = item["memory_id"], item["words"]
                before = conn.execute(
                    "SELECT content, resolution FROM engrams WHERE id = ?", (memory_id,)
                ).fetchone()
                conn.execute(
                    "INSERT INTO versions (engram_id, version_num, content_snapshot, "
                    "resolution_at_version, changed_at, change_reason, author_model, "
                    "author_session) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        memory_id, store._next_version_num(conn, memory_id),
                        before["content"], before["resolution"], now,
                        self.SPLIT_NOTES_VERSION_REASON, item["by"], item["session"],
                    ),
                )
                # Its words at encoding too: resharpen brings a faded memory
                # back as it was encoded, and would bring back the words the
                # correction replaced. The version keeps them.
                conn.execute(
                    "UPDATE engrams SET content = ?, content_at_encoding = ?, "
                    "author_kind = 'agent', author_model = ?, author_session = ? "
                    "WHERE id = ?",
                    (words, words, item["by"], item["session"], memory_id),
                )
                conn.execute("DELETE FROM engrams_fts WHERE id = ?", (memory_id,))
                conn.execute(
                    "INSERT INTO engrams_fts (id, content) VALUES (?, ?)", (memory_id, words)
                )
                if "embeddings" in tables:
                    conn.execute("DELETE FROM embeddings WHERE engram_id = ?", (memory_id,))
                if "passage_vectors" in tables:
                    conn.execute("DELETE FROM passage_vectors WHERE item_id = ?", (memory_id,))
            for item in found["behind"]:
                note_id, replacement_id = item["note_id"], item["replacement_id"]
                signed = conn.execute(
                    "SELECT author_model, author_session FROM hypomnema_entries WHERE id = ?",
                    (note_id,),
                ).fetchone()
                resign = signed is not None and (
                    (signed[0] or "") != item["by"] or (signed[1] or "") != item["session"]
                )
                if item["words_change"] or resign:
                    # The note becomes the replacement's: its words and its
                    # signer. The revision keeps what it said and who signed it.
                    store.revise_hypomnema_entry(
                        note_id,
                        item["words"],
                        reason=(
                            "repair split-notes: a correction replaced its memory "
                            f"{item['memory_id']} with {replacement_id} and left this "
                            "note behind; it "
                            + ("takes the correction's words" if item["words_change"]
                               else "moves to it and takes its signer")
                        ),
                        author_model=item["by"],
                        author_session=item["session"],
                        **scope,
                    )
                conn.execute(
                    "UPDATE hypomnema_entries SET graduated_to_engram_id = ?, "
                    "related_engram_id = ? WHERE id = ?",
                    (replacement_id, replacement_id, note_id),
                )
                store.record_correction(
                    note_id=note_id,
                    engram_id=replacement_id,
                    replaced_notes=[],
                    replaced_engrams=[item["memory_id"]],
                    words_before=None,
                    author_model=item["by"],
                    author_session=item["session"],
                )
            return {"ahead": len(found["ahead"]), "behind": len(found["behind"])}

        return self._run_repair(
            "split-notes", plan, write=write,
            find=self._split_notes_in,
            todo=lambda found: bool(found["ahead"] or found["behind"]),
            apply=apply,
        )

    def _split_notes_in(self, store: EngramStore) -> dict[str, Any]:
        """The live notes in this scope that say something their memory does
        not, read from ``store`` (read-only or the writer). Reads only.

        A note and its memory carry the same words: the note's own words
        (without a reflection added later) are the memory's (without the
        context a capture adds), as it holds them now or as it was encoded; a
        memory that faded keeps its encoded words. Code before one capture
        was one object left two kinds of pair apart:

        - ``ahead``: a correction naming the note rewrote it in place and left
          its memory as it was. The memory holds, word for word, what the
          note said before a correction, so the note's words are the newer.
        - ``behind``: a correction naming the memory archived it and saved the
          correction as a new memory without a note, leaving the note over
          the archived one. The new memory is the one the old one's lineage
          names or, where no lineage was recorded, the only memory in this
          scope saved from a session as a correction within one correction
          call after the old one was archived for one, with no note of its
          own. Its words are the newer, unless the note was rewritten too.

        Left alone and listed: ``differ``, a pair apart for no correction
        this can see, and ``unclear``, a pair this can't join without a
        guess: the replacement can't be told, is gone or already has a note;
        the note's words match neither memory; or two notes would land on one
        memory.
        """
        from .store.sqlite_store import CAPTURE_WINDOW_SECONDS

        agent, person, project = (
            self.scope.agent_id, self.scope.person_id, self.scope.project_scope,
        )
        conn = store._get_conn()
        rows = conn.execute(
            """
            SELECT h.id AS note_id, h.content AS note_content, h.revisions_json,
                   h.author_model AS note_by, h.author_session AS note_session,
                   m.id AS memory_id, m.state, m.content, m.content_at_encoding,
                   m.lineage, a.archive_reason, a.archived_at
            FROM hypomnema_entries h
            JOIN engrams m ON m.id = h.graduated_to_engram_id
            LEFT JOIN archive a ON a.id = m.id
            WHERE h.agent_id = ? AND h.person_id = ? AND h.project_scope = ?
              AND h.entry_kind = 'continuity' AND h.active = 1
              AND m.owner_agent_id = h.agent_id AND m.person_id = h.person_id
              AND m.project_scope = h.project_scope
            ORDER BY h.created_at, h.id
            """,
            (agent, person, project),
        ).fetchall()

        def moment(at: str | None) -> datetime | None:
            try:
                return datetime.fromisoformat(str(at))
            except (TypeError, ValueError):
                return None

        def memory(memory_id: str) -> sqlite3.Row | None:
            return conn.execute(
                "SELECT id, state, content, author_model, author_session, "
                "(SELECT COUNT(*) FROM hypomnema_entries h WHERE h.entry_kind = 'continuity' "
                " AND h.active = 1 AND h.graduated_to_engram_id = e.id) AS notes "
                "FROM engrams e WHERE id = ? AND owner_agent_id = ? AND person_id = ? "
                "AND project_scope = ?",
                (memory_id, agent, person, project),
            ).fetchone()

        def replacement(row: sqlite3.Row) -> sqlite3.Row | None:
            later = self._json(row["lineage"], {}).get("superseded_by")
            if later:
                return memory(str(later))
            archived = moment(row["archived_at"])
            if archived is None:
                return None
            found = []
            for candidate in conn.execute(
                "SELECT id, created_at FROM engrams e "
                "WHERE owner_agent_id = ? AND person_id = ? AND project_scope = ? "
                "AND id != ? AND tags LIKE '%\"correction\"%' "
                "AND CASE WHEN json_valid(source) THEN json_extract(source, '$.type') END "
                "= 'session' "
                "AND NOT EXISTS (SELECT 1 FROM hypomnema_entries h "
                "  WHERE h.graduated_to_engram_id = e.id OR h.related_engram_id = e.id)",
                (agent, person, project, row["memory_id"]),
            ).fetchall():
                made = moment(candidate["created_at"])
                if made is not None and archived <= made <= archived + timedelta(
                    seconds=CAPTURE_WINDOW_SECONDS
                ):
                    found.append(candidate["id"])
            return memory(found[0]) if len(found) == 1 else None

        found: dict[str, Any] = {
            "notes": len(rows), "same": 0, "ahead": [], "behind": [], "differ": [], "unclear": [],
        }
        for row in rows:
            said = self._note_head({"content": row["note_content"]})
            item = {
                "note_id": row["note_id"],
                "memory_id": row["memory_id"],
                "note_words": said,
                "memory_words": self._memory_words(row["content"]),
            }
            held = {
                self._plain(self._memory_words(row["content"])),
                self._plain(self._memory_words(row["content_at_encoding"])),
            }
            reason = str(row["archive_reason"] or "") if row["state"] == "archived" else ""
            if _archived_by_replacement(reason):
                # A correction replaced its memory.
                later = replacement(row)
                if later is None or later["state"] not in ("active", "dormant") or later["notes"]:
                    found["unclear"].append(item)
                    continue
                words = self._memory_words(later["content"])
                if self._plain(said) in held:
                    words_change = self._plain(said) != self._plain(words)
                elif self._plain(said) == self._plain(words):
                    words_change = False
                else:
                    # Rewritten in place as well: whose words are newer is
                    # not for this repair to guess.
                    found["unclear"].append(item)
                    continue
                found["behind"].append({
                    **item,
                    "replacement_id": later["id"],
                    "words": words,
                    "words_change": words_change,
                    "by": later["author_model"] or "",
                    "session": later["author_session"] or "",
                })
                continue
            if self._plain(said) in held:
                found["same"] += 1
                continue
            if row["state"] != "archived":
                corrected_from = {
                    self._plain(self._note_head({"content": revision.get("prior_content")}))
                    for revision in self._json(row["revisions_json"], [])
                    if isinstance(revision, dict)
                    and str(revision.get("reason") or "").startswith("simple correction")
                }
                if self._plain(self._memory_words(row["content"])) in corrected_from:
                    found["ahead"].append({
                        **item,
                        "words": said,
                        "by": row["note_by"] or "",
                        "session": row["note_session"] or "",
                    })
                    continue
            # Apart for no correction this can see, or over a memory that
            # faded or was forgotten (the note shares its fate): left alone.
            found["differ"].append(item)
        # Two notes that would land on one memory: which one it keeps is not
        # for this repair to choose, so both are left alone.
        landing: dict[str, int] = {}
        for item in found["ahead"]:
            landing[item["memory_id"]] = landing.get(item["memory_id"], 0) + 1
        for item in found["behind"]:
            landing[item["replacement_id"]] = landing.get(item["replacement_id"], 0) + 1
        for kind, key in (("ahead", "memory_id"), ("behind", "replacement_id")):
            clash = [item for item in found[kind] if landing[item[key]] > 1]
            found[kind] = [item for item in found[kind] if landing[item[key]] == 1]
            found["unclear"].extend(clash)
        return found

    def repair_archive_rows(self, *, write: bool = False) -> dict[str, Any]:
        """Show, and with ``write`` drop, archive rows that only repeat a
        memory that is no longer archived.

        The archive keeps a memory's words when it is archived. A memory that
        came back (woken by recall, or set back by an older repair) left its
        row behind: on a copy of the live store, 1,392 rows for memories that
        are quiet again. A row goes only when its words are the memory's words
        now, word for word; a row whose words differ is history and stays, as
        does every row for a memory still archived or no longer in the store.
        Across the whole store: the archive has no scope.
        """
        plan: dict[str, Any] = {
            "db_path": str(self.db_path),
            "exists": self.db_path.exists(),
            "older_than_store": False,
            "found": None,
            "done": None,
            "backup": None,
        }

        def find(store: EngramStore) -> dict[str, Any]:
            rows = store._get_conn().execute(
                "SELECT a.id, e.id IS NOT NULL AS held, e.state, "
                "a.content = e.content AND a.content_at_encoding = e.content_at_encoding "
                "AS same FROM archive a LEFT JOIN engrams e ON e.id = a.id ORDER BY a.id"
            ).fetchall()
            found: dict[str, Any] = {
                "rows": len(rows), "archived": 0, "gone": 0,
                "repeats": [], "history": [], "repeats_by_state": {},
            }
            for row in rows:
                if not row["held"]:
                    found["gone"] += 1
                elif row["state"] == "archived":
                    found["archived"] += 1
                elif row["same"]:
                    found["repeats"].append(row["id"])
                    state = row["state"]
                    found["repeats_by_state"][state] = found["repeats_by_state"].get(state, 0) + 1
                else:
                    found["history"].append(row["id"])
            return found

        def apply(store: EngramStore, found: dict[str, Any]) -> dict[str, int]:
            # The condition again in the statement: a row goes only while it
            # repeats a memory that is not archived.
            cursor = store._get_conn().executemany(
                "DELETE FROM archive WHERE id = ? AND EXISTS (SELECT 1 FROM engrams e "
                "WHERE e.id = archive.id AND e.state != 'archived' "
                "AND e.content = archive.content "
                "AND e.content_at_encoding = archive.content_at_encoding)",
                [(row_id,) for row_id in found["repeats"]],
            )
            return {"dropped": max(0, cursor.rowcount)}

        return self._run_repair(
            "archive-rows", plan, write=write, find=find,
            todo=lambda found: bool(found["repeats"]), apply=apply,
        )

    def repair_dead_embeddings(self, *, write: bool = False) -> dict[str, Any]:
        """Show, and with ``write`` prune, stored vectors from embedding
        models this process does not use.

        A vector is compared only with vectors from the same model, so one
        from any other model is never read: on a copy of the live store,
        3,494 whole-text vectors from gemini-embedding-2 and its preview,
        beside the local model's. Which model is in use is decided here as
        recall decides it (``EmbeddingIndex``). With no model set up in this
        process nothing can be told dead from alive, and nothing is pruned.
        Vectors are rebuilt from the words at any time; they are never memory
        themselves. Across the whole store: vectors have no scope.
        """
        index = EmbeddingIndex(read_only=True)
        here = index.status()
        model = here["model"] if here["active"] else None
        reason = here["reason"]
        if model is not None and not index.verify():
            # Selected isn't proven: a local model that isn't cached, or a key
            # that doesn't work, embeds nothing, and then no vector may be
            # called dead. The probe is the one doctor makes.
            model = None
            reason = index.unavailable_reason or "the embedding model could not embed a probe here"
        plan: dict[str, Any] = {
            "db_path": str(self.db_path),
            "exists": self.db_path.exists(),
            "older_than_store": False,
            "model": model,
            "backend": here["backend"],
            "reason": reason,
            "found": None,
            "done": None,
            "backup": None,
        }

        def find(store: EngramStore) -> dict[str, Any]:
            conn = store._get_conn()
            tables = self._tables(store)
            counts = {}
            for table in ("embeddings", "passage_vectors"):
                counts[table] = {
                    row[0]: int(row[1]) for row in conn.execute(
                        f"SELECT model_name, COUNT(*) FROM {table} GROUP BY model_name "
                        "ORDER BY COUNT(*) DESC, model_name"
                    ).fetchall()
                } if table in tables else {}
            dead = sorted(
                {name for table in counts.values() for name in table if name != model}
            ) if model else []
            return {**counts, "dead": dead}

        def apply(store: EngramStore, found: dict[str, Any]) -> dict[str, int]:
            conn = store._get_conn()
            marks = ", ".join("?" for _ in found["dead"])
            done = {}
            for table in ("embeddings", "passage_vectors"):
                done[table] = max(0, conn.execute(
                    f"DELETE FROM {table} WHERE model_name IN ({marks})", found["dead"],
                ).rowcount) if found[table] else 0
            return done

        return self._run_repair(
            "dead-embeddings", plan, write=write, find=find,
            todo=lambda found: bool(found["dead"]), apply=apply,
        )

    def repair_placeholder_impacts(self, *, write: bool = False) -> dict[str, Any]:
        """Show, and with ``write`` empty, the meanings the server wrote
        where the agent's go (``PLACEHOLDER_IMPACTS_EMPTIED``).

        A correction wrote "Correction to earlier continuity." or "Corrected
        continuity for future interactions." where the meaning goes, until
        code version 10 left it empty; promotion writes "Stable continuity
        promoted during simple maintenance." None is anyone's meaning. Emptied,
        the meaning is left to the agent: a memory without one is asked about
        as one with a placeholder always was (``_enqueue_impact_reflections``
        treats the two alike). The memory's words and history are untouched.
        The older capture path's phrases ("Durable continuity captured from
        the session." and the rest of ``TEMPLATED_IMPACTS``) are the server's
        too, and are emptied the same way. Across the whole store.
        """
        plan: dict[str, Any] = {
            "db_path": str(self.db_path),
            "exists": self.db_path.exists(),
            "older_than_store": False,
            "found": None,
            "done": None,
            "backup": None,
        }
        emptied = self.PLACEHOLDER_IMPACTS_EMPTIED
        others = sorted(TEMPLATED_IMPACTS - set(emptied))
        trimmed = "trim(impact, ' ' || char(9) || char(10) || char(13))"

        def find(store: EngramStore) -> dict[str, Any]:
            texts = [*emptied, *others]
            rows = store._get_conn().execute(
                f"SELECT id, {trimmed} AS said FROM engrams "
                f"WHERE {trimmed} IN ({', '.join('?' for _ in texts)}) ORDER BY id",
                texts,
            ).fetchall()
            found: dict[str, Any] = {
                "by_text": {text: [] for text in emptied},
                "left": {},
            }
            for row in rows:
                if row["said"] in found["by_text"]:
                    found["by_text"][row["said"]].append(row["id"])
                else:
                    found["left"][row["said"]] = found["left"].get(row["said"], 0) + 1
            return found

        def apply(store: EngramStore, found: dict[str, Any]) -> dict[str, int]:
            cursor = store._get_conn().executemany(
                f"UPDATE engrams SET impact = '', impact_source = '' "
                f"WHERE id = ? AND {trimmed} = ?",
                [
                    (engram_id, text)
                    for text, ids in found["by_text"].items() for engram_id in ids
                ],
            )
            return {"emptied": max(0, cursor.rowcount)}

        return self._run_repair(
            "placeholder-impacts", plan, write=write, find=find,
            todo=lambda found: any(found["by_text"].values()), apply=apply,
        )

    def repair_word_questions(self, *, write: bool = False) -> dict:
        """Show, and with ``write`` remove, the unanswered word-count belief
        asks in this scope that hold none of the agent's words.

        Code before version 13 asked whether a single recurring word was a
        belief (``_WORD_QUESTION``); on a real store, 248 asks about words like
        "need" and "branch", 4% of questions ever answered. An ask the agent
        wrote on, or answered, stays: those are its words.
        """
        agent, person, project = (
            self.scope.agent_id, self.scope.person_id, self.scope.project_scope,
        )
        plan = {
            "target": (agent, person, project), "db_path": str(self.db_path),
            "exists": self.db_path.exists(), "older_than_store": False,
            "found": None, "done": None, "backup": None,
        }

        def find(store: EngramStore) -> dict:
            rows = store._get_conn().execute(
                "SELECT id, prompt, answer FROM reflection_queue WHERE agent_id = ? "
                "AND person_id = ? AND project_scope = ? AND kind = 'belief' "
                "AND answered_at IS NULL ORDER BY id", (agent, person, project),
            ).fetchall()
            found = {"empty": [], "worded": []}
            for row in rows:
                if _WORD_QUESTION.match(row["prompt"] or ""):
                    key = "worded" if (row["answer"] or "").strip() else "empty"
                    found[key].append(row["id"])
            return found

        def apply(store: EngramStore, found: dict) -> dict:
            cursor = store._get_conn().executemany(
                "DELETE FROM reflection_queue WHERE id = ? AND answered_at IS NULL",
                [(row_id,) for row_id in found["empty"]],
            )
            return {"removed": max(0, cursor.rowcount)}

        return self._run_repair(
            "word-questions", plan, write=write, find=find,
            todo=lambda found: bool(found["empty"]), apply=apply,
        )

    def repair_early_lessons(self, *, write: bool = False) -> dict:
        """Show, and with ``write`` fold back, the lessons drawn before their
        memory faded, and the "this is fading" questions about memories in reach.

        Before version 13 softening ignored ``softening_threshold``, so a
        day-old memory counted as fading: its meaning was copied word for word
        into an unsigned lesson. Such a lesson (drawn sooner after every memory
        it came from than the memory could have faded, by
        ``_early_window_hours``, and none of which has faded now) is archived
        (recall still finds it by id or with ``include_archived``) and its
        ``distilled_into`` links go, so the memory draws its lesson anew when it
        really fades. A signed lesson, or one drawn later, stays: a memory that
        really faded and was recalled since is in reach again, and its lesson is
        real. The memory keeps its meaning throughout. Unanswered fading
        questions in the lesson pass's own words (``_FADING_QUESTION``) with no
        words of the agent's, asked that early about a memory still in reach,
        are removed; it is asked again when it fades.
        """
        agent, person, project = (
            self.scope.agent_id, self.scope.person_id, self.scope.project_scope,
        )
        try:
            consolidation = load_config().get("consolidation", {}) or {}
        except Exception:
            consolidation = {}
        threshold = consolidation.get("softening_threshold", 0.15)
        window_days = _early_window_hours(consolidation) / 24.0
        plan = {
            "target": (agent, person, project), "db_path": str(self.db_path),
            "exists": self.db_path.exists(), "older_than_store": False,
            "found": None, "done": None, "backup": None,
        }

        def find(store: EngramStore) -> dict:
            conn = store._get_conn()
            # Only what older rules drew: anything newer than the first time
            # the fading rule's code opened this store was drawn by that rule.
            # A store that newer code created never saw version 13; the rule
            # began the first time any code at or above it opened the store.
            opened = []
            for key, value in conn.execute(
                "SELECT key, value FROM meta WHERE key LIKE 'code_version_%_first_opened_at'",
            ).fetchall():
                version = re.fullmatch(r"code_version_(\d+)_first_opened_at", key)
                moment = _moment(value)
                if version and int(version.group(1)) >= _FADING_RULE_VERSION and moment is not None:
                    opened.append(moment)
            rule_since = min(opened) if opened else None

            def older_rule(created_at: str | None) -> bool:
                moment = _moment(created_at)
                return rule_since is None or (moment is not None and moment < rule_since)

            rows = conn.execute(
                "SELECT id, tags, content, created_at FROM engrams WHERE owner_agent_id = ? "
                "AND person_id = ? AND project_scope = ? AND state = 'active' "
                "AND COALESCE(author_model, '') = '' ORDER BY id", (agent, person, project),
            ).fetchall()
            lessons = []
            for row in rows:
                tags = self._json(row["tags"], [])
                if not ({"lesson", "distilled"} & set(tags)):
                    continue
                if not older_rule(row["created_at"]):
                    continue
                sources = conn.execute(
                    "SELECT e.state, e.accessibility, trim(e.impact) = trim(?) AS same, "
                    "julianday(?) - julianday(e.created_at) AS days "
                    "FROM connections c LEFT JOIN engrams e ON e.id = c.source_id "
                    "WHERE c.target_id = ? AND c.relation = 'distilled_into'",
                    (row["content"], row["created_at"], row["id"]),
                ).fetchall()
                # Early by history, not by today's accessibility alone: drawn
                # sooner after each memory it came from than that memory could
                # have faded (_early_window_hours), and none has faded now. A
                # memory written after the lesson joined it later (it faded and
                # reinforced it), so the lesson's own time says nothing about
                # that link: such a lesson stays.
                if sources and all(
                    source["state"] == "active" and source["accessibility"] >= threshold
                    and source["days"] is not None and 0 <= source["days"] < window_days
                    for source in sources
                ) and any(source["same"] for source in sources):
                    lessons.append(row["id"])
            questions = [row["id"] for row in conn.execute(
                "SELECT q.id, q.answer, q.created_at FROM reflection_queue q JOIN engrams e ON e.id = q.target_id "
                "WHERE q.agent_id = ? AND q.person_id = ? AND q.project_scope = ? "
                "AND q.kind = 'lesson' AND q.answered_at IS NULL AND q.prompt = ? "
                "AND e.state = 'active' AND e.accessibility >= ? "
                "AND julianday(q.created_at) - julianday(e.created_at) < ? ORDER BY q.id",
                (agent, person, project, _FADING_QUESTION, threshold, window_days),
            ).fetchall() if not (row["answer"] or "").strip() and older_rule(row["created_at"])]
            return {"lessons": lessons, "questions": questions}

        def apply(store: EngramStore, found: dict) -> dict:
            conn = store._get_conn()
            archived = 0
            for lesson_id in found["lessons"]:
                sources = conn.execute(
                    "SELECT source_id FROM connections WHERE target_id = ? "
                    "AND relation = 'distilled_into'", (lesson_id,),
                ).fetchall()
                store.remove_connections([
                    (row["source_id"], lesson_id, "distilled_into") for row in sources
                ])
                store.archive_engram(
                    store.get_engram(lesson_id), reason=EARLY_LESSON_ARCHIVE_REASON,
                )
                archived += 1
            cursor = conn.executemany(
                "DELETE FROM reflection_queue WHERE id = ? AND answered_at IS NULL",
                [(row_id,) for row_id in found["questions"]],
            )
            return {"lessons": archived, "questions": max(0, cursor.rowcount)}

        return self._run_repair(
            "early-lessons", plan, write=write, find=find,
            todo=lambda found: bool(found["lessons"] or found["questions"]), apply=apply,
        )

    def repair_faded_words(self, *, write: bool = False) -> dict[str, Any]:
        """Show, and with ``write`` restore, the live memories in this scope
        whose words a model-less softening cut, from the words they were
        encoded with.

        Before ``soften_without_model`` defaulted to False, softening rewrote
        an old memory's words to their first sentence and "... [details
        faded]", or to "An impression related to <first word>... [faded]",
        and kept the full words only as a version. ``repair-softening``
        restores from that version; where it is gone the words survive in
        ``content_at_encoding``, which nothing rewrites. A memory comes back
        only when it is live (active or quiet) and its words are exactly what
        that softening makes of its words at encoding (``_cut_from``), so the
        cut words came from those and nothing written since is lost; any
        other is listed and left. The cut words are kept as a version; the
        memory is at full resolution, searched by its words at once, and
        waits for the meaning index. Its state, strength and accessibility
        stay as they are.
        """
        from .consolidation.softening import _RULE_BASED_TAILS

        agent, person, project = (
            self.scope.agent_id, self.scope.person_id, self.scope.project_scope,
        )
        plan: dict[str, Any] = {
            "target": (agent, person, project),
            "db_path": str(self.db_path),
            "exists": self.db_path.exists(),
            "older_than_store": False,
            "found": None,
            "done": None,
            "backup": None,
        }
        tails = " OR ".join("rtrim(content) LIKE ?" for _ in _RULE_BASED_TAILS)

        def find(store: EngramStore) -> dict[str, Any]:
            rows = store._get_conn().execute(
                "SELECT id, state, content, content_at_encoding FROM engrams "
                "WHERE owner_agent_id = ? AND person_id = ? AND project_scope = ? "
                f"AND state IN ('active', 'dormant') AND ({tails}) ORDER BY id",
                (agent, person, project, *(f"%{tail}" for tail in _RULE_BASED_TAILS)),
            ).fetchall()
            found: dict[str, Any] = {"faded": len(rows), "restorable": [], "left": []}
            for row in rows:
                item = {
                    "id": row["id"],
                    "state": row["state"],
                    "words": row["content"] or "",
                    "encoded": row["content_at_encoding"] or "",
                }
                if _cut_from(item["words"], item["encoded"]):
                    found["restorable"].append(item)
                else:
                    found["left"].append(item)
            return found

        def apply(store: EngramStore, found: dict[str, Any]) -> dict[str, int]:
            tables = self._tables(store)
            conn = store._get_conn()
            restored = 0
            for item in found["restorable"]:
                engram = store.get_engram(item["id"])
                if (
                    engram is None or engram.state not in ("active", "dormant")
                    or not _cut_from(engram.content, engram.content_at_encoding)
                ):
                    continue
                engram.add_version(reason=self.FADED_WORDS_VERSION_REASON)
                engram.content = engram.content_at_encoding
                engram.resolution = 1.0
                store.save_engram(engram)
                # Its vectors were made from the cut words: it waits for the
                # meaning index, and is never found by that meaning.
                if "embeddings" in tables:
                    conn.execute("DELETE FROM embeddings WHERE engram_id = ?", (engram.id,))
                if "passage_vectors" in tables:
                    conn.execute("DELETE FROM passage_vectors WHERE item_id = ?", (engram.id,))
                restored += 1
            return {"restored": restored}

        return self._run_repair(
            "faded-words", plan, write=write, find=find,
            todo=lambda found: bool(found["restorable"]), apply=apply,
        )

    def close(self) -> None:
        if self._store is not None and self._open_shared_store is None:
            self._store.close()
        self._store = None
        self._encoder = None
        self._retriever = None
        # The meaning index holds its own connection to the store. Left open, the
        # store's last close isn't the last: its writes stay in the WAL, and a copy
        # of the database file alone holds none of them.
        if self._embedding_index is not None and self._owns_embedding_index:
            try:
                self._embedding_index.close()
            except Exception:
                pass
        self._embedding_index = None
        self._llm_client = None

    def execute_host_mutation(
        self,
        operation: str,
        arguments: Mapping[str, Any],
        *,
        host_namespace: str,
        idempotency_key: str,
        protocol_version: int = HOST_MUTATION_PROTOCOL_VERSION,
    ) -> dict[str, Any]:
        """Execute one durable host request with exactly-once Core effects.

        The idempotency claim, all Core SQLite writes, and the serialized
        result commit in one transaction. A retry with the same namespace/key
        returns the original result. Reusing that key for different operation,
        arguments, protocol, or runtime scope fails closed.

        Embeddings are deliberately outside this guarantee: they are a
        rebuildable retrieval cache stored through a separate connection.
        Host mutations temporarily suppress embedding writes so they cannot
        break or delay the atomic Core transaction.
        """

        if protocol_version != HOST_MUTATION_PROTOCOL_VERSION:
            raise ValueError(
                "Unsupported host mutation protocol version: "
                f"{protocol_version}; expected {HOST_MUTATION_PROTOCOL_VERSION}"
            )
        operation = (operation or "").strip().lower()
        if operation not in HOST_MUTATION_OPERATIONS:
            supported = ", ".join(sorted(HOST_MUTATION_OPERATIONS))
            raise ValueError(f"Unsupported host mutation operation: {operation!r}; {supported}")
        namespace = (host_namespace or "").strip()
        key = (idempotency_key or "").strip()
        if not namespace or len(namespace) > 128:
            raise ValueError("host_namespace must contain 1-128 characters")
        if not key or len(key) > 256:
            raise ValueError("idempotency_key must contain 1-256 characters")
        if not isinstance(arguments, Mapping):
            raise TypeError("arguments must be a mapping")

        scope = {
            "agent_id": self.scope.agent_id,
            "person_id": self.scope.person_id,
            "project_scope": self.scope.project_scope,
        }
        request = {
            "protocol_version": protocol_version,
            "operation": operation,
            "scope": scope,
            "arguments": dict(arguments),
        }
        try:
            request_json = json.dumps(
                request, ensure_ascii=True, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("host mutation arguments must be finite JSON values") from exc
        if len(request_json.encode("utf-8")) > _MAX_HOST_MUTATION_REQUEST_BYTES:
            raise ValueError("host mutation request exceeds 1 MiB")
        request_sha256 = hashlib.sha256(request_json.encode("utf-8")).hexdigest()
        scope_json = json.dumps(scope, sort_keys=True, separators=(",", ":"))

        self._ensure_init()
        assert self._store is not None
        assert self._encoder is not None

        # The embedding table shares the database file through another SQLite
        # connection. It is a rebuildable cache, not canonical memory state.
        encoder_embedding = self._encoder._embedding_index
        runtime_embedding = self._embedding_index
        runtime_state = (
            self._session_id,
            self._agent_model_hint,
            self._llm_client,
            self.last_dream_note_id,
            self.last_dream_narrative,
        )
        self._encoder._embedding_index = None
        self._embedding_index = None
        prior_host_mutation_active = self._host_mutation_active
        self._host_mutation_active = True
        try:
            with self._store.transaction():
                prior = self._store.get_host_mutation(namespace, key)
                if prior is not None:
                    if prior["request_sha256"] != request_sha256:
                        raise HostMutationConflictError(
                            "idempotency key already belongs to a different request"
                        )
                    if not prior.get("completed_at") or prior.get("result_json") is None:
                        raise RuntimeError("incomplete host mutation ledger row")
                    result = json.loads(prior["result_json"])
                    replayed = True
                else:
                    self._store.begin_host_mutation(
                        host_namespace=namespace,
                        idempotency_key=key,
                        protocol_version=protocol_version,
                        operation=operation,
                        scope_json=scope_json,
                        request_sha256=request_sha256,
                    )
                    handler = getattr(self, operation)
                    result = handler(**dict(arguments))
                    result_json = json.dumps(
                        result, ensure_ascii=True, sort_keys=True,
                        separators=(",", ":"), allow_nan=False,
                    )
                    if len(result_json.encode("utf-8")) > _MAX_HOST_MUTATION_REQUEST_BYTES:
                        raise ValueError("host mutation result exceeds 1 MiB")
                    self._store.complete_host_mutation(
                        host_namespace=namespace,
                        idempotency_key=key,
                        result_json=result_json,
                    )
                    replayed = False
        except Exception:
            (
                self._session_id,
                self._agent_model_hint,
                self._llm_client,
                self.last_dream_note_id,
                self.last_dream_narrative,
            ) = runtime_state
            self._encoder._llm_client = self._llm_client
            raise
        finally:
            self._host_mutation_active = prior_host_mutation_active
            self._encoder._embedding_index = encoder_embedding
            self._embedding_index = runtime_embedding

        return {
            "protocol_version": protocol_version,
            "operation": operation,
            "idempotency_key": key,
            "replayed": replayed,
            "result": result,
        }

    def _ensure_init(self) -> None:
        if self._store is not None:
            return

        if self._read_only:
            self._store = ReadOnlyEngramStore(self.scope.db_path)
            # A read-only index opens the database read-only and creates no
            # table. It only gets the path when a vector table is already
            # there: with none there are no stored vectors to count anyway.
            has_vectors = self._store._get_conn().execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                "AND name IN ('embeddings', 'passage_vectors')"
            ).fetchone() is not None
            self._embedding_index = EmbeddingIndex(
                db_path=self.scope.db_path if has_vectors else None,
                read_only=True,
            )
        elif self._open_shared_store is not None:
            store, shared_index = self._open_shared_store()
            self._embedding_index = shared_index if shared_index is not None else maintenance_index(self.scope.db_path)
            self._owns_embedding_index = shared_index is None
            self._store = store
        else:
            # Opening the store for writing records this code's version in it
            # (EngramStore._record_code_version), so a server still running
            # older code stops maintaining it.
            self._store = EngramStore(self.scope.db_path)
            self._embedding_index = maintenance_index(self.scope.db_path)
        # The agent's self-declared model, recorded for the record rather
        # than to gate anything. Read straight from the freshly created
        # store: _get_meta would re-enter init.
        self._agent_model_hint = self._store.get_meta(self._meta_key("agent_model"))
        try:
            from .llm import create_client

            self._llm_client = (
                create_client(agent_model_hint=self._agent_model_hint)
                if self._use_dedicated_model and _dedicated_model_requested()
                else None
            )
        except Exception:
            self._llm_client = None

        # The encoding section of ~/.mnemos/config.json, so what it sets (the
        # bar for links made at save time) is applied rather than silently
        # replaced by the defaults.
        try:
            encoding_config = load_config().get("encoding")
        except Exception:
            encoding_config = None
        self._encoder = Encoder(
            self._store,
            embedding_index=self._embedding_index,
            llm_client=self._llm_client,
            config=encoding_config,
        )
        self._retriever = ReactiveRetriever(
            self._store,
            embedding_index=self._embedding_index,
        )

    def warm(self) -> None:
        """Do a first call's slow work before the call comes: open the store
        (its checks), import the meaning model's libraries and load a local
        model. A session's first capture waited for all of it, 2 to 5 s on a
        real store and more on a busy Mac, while the next took 0.1 s. Counts
        no session, marks no lived day and runs no maintenance: those belong
        to the first call."""
        self._ensure_init()
        if self._embedding_index is not None:
            self._embedding_index.warm()

    def _older_than_store(self) -> int | None:
        """The store's minimum when this code is older than it, else None.

        Read on every call, not only at startup: a server that has run for
        days learns here that a newer Mnemos has opened the store since.
        """
        assert self._store is not None
        minimum = self._store.min_code_version()
        if minimum is not None and minimum > MAINTENANCE_CODE_VERSION:
            return minimum
        return None

    def _stale(self) -> bool:
        """Whether this code is older than the store, asked by a tool result.

        A tool can return before it opens the store (an empty capture, say).
        Then the store is looked at read-only, and a store that does not exist
        is not brought into being by asking.
        """
        if self._store is not None:
            return self._older_than_store() is not None
        if not self.db_path.exists():
            return False
        peek = ReadOnlyEngramStore(self.db_path)
        try:
            minimum = peek.min_code_version()
        except sqlite3.Error:
            return False
        finally:
            peek.close()
        return minimum is not None and minimum > MAINTENANCE_CODE_VERSION

    def code_versions(self) -> dict[str, Any]:
        """The maintenance code version running here, and the store's minimum.

        Read-only, and never creates a store. ``older_than_store`` is true once
        a newer Mnemos has opened this store, which is when this process stops
        maintaining it.
        """
        store_minimum = None
        if self.db_path.exists():
            self._ensure_init()
            assert self._store is not None
            store_minimum = self._store.min_code_version()
        return {
            "running": MAINTENANCE_CODE_VERSION,
            "store_minimum": store_minimum,
            "older_than_store": (
                store_minimum is not None and store_minimum > MAINTENANCE_CODE_VERSION
            ),
        }

    def _stats(self) -> dict[str, Any]:
        self._ensure_init()
        assert self._store is not None
        return self._store.get_stats(
            self.scope.agent_id, person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
        )

    def _meta_key(self, name: str) -> str:
        return _scoped_meta_key(self.scope.agent_id, self.scope.person_id, self.scope.project_scope, name)

    def _get_meta(self, name: str, default: str | None = None) -> str | None:
        self._ensure_init()
        assert self._store is not None
        return self._store.get_meta(self._meta_key(name), default)

    def _set_meta(self, name: str, value: str) -> None:
        self._ensure_init()
        assert self._store is not None
        self._store.set_meta(self._meta_key(name), value)

    def _current_session(self) -> int:
        """Bump the persisted session counter once per runtime instance."""

        if self._session_id is None:
            counter = int(self._get_meta("session_counter", "0") or 0) + 1
            self._set_meta("session_counter", str(counter))
            self._session_id = counter
        return self._session_id

    def _onboarding_status(self, persist: bool = True) -> dict:
        """Where this scope stands in the first-session onboarding ritual.

        Returns {"stage": str, "introduced": bool, "captured": bool}. Stores
        that predate onboarding are grandfathered: any existing memory marks
        the scope complete so an established agent never sees the ritual.
        """

        stage = self._get_meta("onboarding_stage")
        stats = self._stats()
        if stage is None:
            existing = (
                stats.get("engrams_active", 0)
                + stats.get("engrams_consolidating", 0)
                + stats.get("engrams_dormant", 0)
                + stats.get("engrams_archived", 0)
                + stats.get("archived", 0)
                + stats.get("hypomnema_total", 0)
            )
            if existing > 0:
                stage = "complete"
                if persist:
                    self._set_meta("onboarding_stage", stage)
                    self._set_meta("verified_at", "skipped")
            else:
                stage = "fresh"
                if persist:
                    self._set_meta("onboarding_stage", stage)

        introduced = bool(self._get_meta("agent_model"))
        captured = (
            self._get_meta("first_capture") is not None
            or stats.get("hypomnema_total", 0) > 0
        )
        if stage == "fresh" and introduced and captured:
            stage = "complete"
            if persist:
                self._set_meta("onboarding_stage", stage)
        return {"stage": stage, "introduced": introduced, "captured": captured}

    def _onboarding_block(self, status: dict) -> str | None:
        """Build the onboarding reminder for the context packet, if any.

        Where the person can choose quiet hours (Claude Code, and Hermes
        through its provider: ``_hours_place``), the ritual ends with the tour,
        the hours one at a time while they haven't answered, then the page
        (``_ritual_end``). Everywhere else it is as it was."""

        if status["stage"] == "complete":
            return None

        introduced = bool(status["introduced"])
        captured = bool(status["captured"])
        settle, already = self._setup_part(fresh=not introduced and not captured)
        place = self._hours_place()
        end = self._ritual_end(place) if place else None
        if not introduced and not captured:
            steps = _RITUAL_STEPS if end is None else "\n".join([
                _RITUAL_STEPS.split("\n6. ", 1)[0],
                *(f"{number}. {line}" if index == 0 else line
                  for number, part in enumerate(end, start=6)
                  for index, line in enumerate(part)),
                _NEVER_MENTION,
            ])
            if not settle and not already:
                return _ONBOARDING_RITUAL if end is None else (
                    f"{_ONBOARDING_HEAD} Before other work, {_RITUAL_INTRO}\n{steps}"
                )
            if settle:
                # One question, so the ritual keeps its warmth: told only to settle
                # these first, an agent in a real session asked them together with
                # the ritual's questions, as one list.
                opening = (
                    "Before other work, make sure it will carry. Tell them about these "
                    "in one short message, in plain words, that asks only whether you "
                    "can set them up, and wait for their answer:"
                )
                then = f"Then, in your next message, {_RITUAL_INTRO}"
            else:
                opening, then = "Before other work:", f"Then {_RITUAL_INTRO}"
            return "\n".join([
                f"{_ONBOARDING_HEAD} {opening}",
                *settle,
                *([already] if already else []),
                then,
                steps,
            ])

        lines = ["ONBOARDING - almost done", *settle]
        if not introduced:
            lines.append(
                "- Call mnemos_introduce with agent_model set to your own model id. "
                "You know what model you are - do not ask the human."
            )
        if not captured:
            lines.append(
                "- Ask the human for one small, true fact about themselves and "
                "capture it with mnemos_capture. If you already know one, capture "
                "it instead of asking."
            )
        if end is not None:
            for part in end:
                lines.extend(part)
            lines.append("This reminder disappears once setup is complete.")
            return "\n".join(lines)
        lines.append(_TOUR.format(settings="", skip="the tour"))
        lines.append("This reminder disappears once setup is complete.")
        return "\n".join(lines)

    def _hours_place(self) -> str | None:
        """Where the person can choose this agent's quiet hours one by one, and
        so gets the tour and the hours' walk-through: "claude-code" (its hours
        run walled in, chosen with ``mnemos hours``), "hermes" (inside Hermes,
        through its provider: the agent makes each with Hermes's own tool and
        keeps the choice with ``mnemos_hour``), or None for every other agent,
        whose words are as they were."""
        # Only a runtime declared "hermes" is Hermes's own provider; any other
        # declaration is identified below like everything else.
        if (self.harness or "").strip().lower() == "hermes":
            return "hermes" if hours_walked_through("hermes", inside_hermes=True) else None
        try:
            from .setup import harnesses

            harness = harnesses.identify(declared=self.harness, client_name=self.client_name)
        except Exception:
            return None
        key = harness.key if harness is not None else "claude-code" if in_claude_code() else None
        return key if hours_walked_through(key) else None

    def _hours_walk(self, place: str, *, before: bool) -> list[str] | None:
        if place == "hermes":
            return _hermes_hours_walk(before=before)
        return _claude_code_hours_walk(self.scope.agent_id, self.db_path, before=before)

    def _told_session(self, place: str) -> str:
        """This session, as the hours' walk-through counts sessions: Claude
        Code's own session id, which the hook is given too; else this
        runtime's session count."""
        if place == "claude-code":
            session = harness_session()
            if session:
                return session
        return f"#{self._current_session()}"

    def _ritual_end(self, place: str) -> list[list[str]]:
        """The ritual's last steps where the person chooses quiet hours: the
        tour, the hours one at a time while they haven't answered (and they
        can run here), then the page. Each step is its lines."""
        walk = None
        answered = not _hours_still_open(self.scope.agent_id)
        if not answered:
            walk = self._hours_walk(place, before=False)
        hermes = place == "hermes"
        settings = ""
        if walk or answered:
            settings = _SETTINGS_IN_HERMES if hermes else _SETTINGS_HERE
        if walk and not _hours_told(
            self._get_meta, self._set_meta, self._told_session(place), at_most=None,
        ):
            walk = None
        if walk and self._get_meta(_HOURS_TOLD_IN_RITUAL) is None:
            self._set_meta(_HOURS_TOLD_IN_RITUAL, "1")
        skip = "the tour or the quiet hours" if walk else "the tour"
        end = [[_TOUR.format(settings=settings, skip=skip)]]
        if walk:
            end.append([f"Then {walk[0][0].lower()}{walk[0][1:]}", *walk[1:]])
        elif answered:
            end.append([_HOURS_ANSWERED])
        if walk or answered:
            end.append([_PAGE_AFTER_IN_HERMES if hermes else _PAGE_AFTER])
        return end

    def _existing_agent_part(self, status: dict) -> str | None:
        """For an agent that already had Mnemos (its ritual done), while its
        person hasn't answered about the quiet hours: what's new, the hours one
        at a time, then the page (``existing_agent_block``), in at most three
        sessions. Never a reason to fail the packet."""
        try:
            if status["stage"] != "complete":
                return None
            place = self._hours_place()
            if place is None or not _hours_still_open(self.scope.agent_id):
                return None
            session = self._told_session(place)
            told = json.loads(self._get_meta(_HOURS_TOLD_META) or "[]")
            if isinstance(told, list) and session not in told and len(told) >= _HOURS_TOLD_AT_MOST:
                return None
            block = existing_agent_block(
                self._hours_walk(place, before=True), hermes=place == "hermes",
                told=self._get_meta(_HOURS_TOLD_IN_RITUAL) is not None,
            )
            if block is None:
                return None
            _hours_told(self._get_meta, self._set_meta, session, at_most=_HOURS_TOLD_AT_MOST)
            return block
        except Exception:
            return None

    def _setup_part(self, *, fresh: bool = True) -> tuple[list[str], str | None]:
        """What the first session must settle so this memory carries, and
        what is already set, for the onboarding ritual. Which agent is reading
        decides what that is: Claude Code (``_claude_code_setup_part``, as it
        always was), another agent Mnemos knows (``_other_setup_part``), or one
        it cannot tell. ``fresh``: the first session, before any of the ritual
        is done (``_onboarding_block``)."""
        try:
            from .setup import harnesses

            harness = harnesses.identify(declared=self.harness, client_name=self.client_name)
        except Exception:
            harness = None
        if harness is not None and harness.key != "claude-code":
            return self._other_setup_part(harness, fresh=fresh)
        if harness is None and not in_claude_code():
            return self._other_setup_part(None, fresh=fresh)
        return self._claude_code_setup_part()

    def _other_setup_part(self, harness, *, fresh: bool = True) -> tuple[list[str], str | None]:
        """The setup part for an agent that is not Claude Code: what its
        setup has and has not given this memory, read from the machine, with
        the one command that finishes it. An agent Mnemos cannot identify is
        told so, and pointed at ``mnemos connect`` (only when an MCP client
        really named itself: a runtime with no client says nothing). Quiet
        hours are never offered: they run Claude Code, and nothing is
        scheduled for another agent. Never a reason to fail the packet."""
        try:
            from .setup import state

            agent_id, db_path = self.scope.agent_id, self.db_path
            if harness is None:
                name = (self.client_name or "").strip()
                if not name or name.lower().startswith(("claude", "cursor")):
                    return [], None
                command = state.command_line(agent_id, db_path, "connect")
                return [], (
                    f"- I can't tell which agent you are running in (your client calls itself "
                    f"{name!r}), so I can't say what is set up for you. Run this, which only "
                    f"reads, and tell them what it finds in a line:\n  {command}\n"
                    "- Quiet hours: I can't say what they would cost or who would see what you "
                    "think over in them, since I can't tell which agent you are, so don't offer them."
                )
            from .setup import connect

            status = connect.status(harness, agent_id, str(db_path))
            missing = []
            if status.wake == "missing":
                missing.append("waking with this memory")
            if status.cue == "missing":
                missing.append("the memories that bear on each message")
            if not status.upkeep:
                missing.append("upkeep between sessions, the memory's own housekeeping")
            settle: list[str] = []
            # Where the host installed Mnemos, it connected it, and the provider keeps the
            # memory tidy in its sessions: connect would schedule its upkeep outside the host.
            if missing and not self.host_manages_install:
                command = state.command_line(
                    agent_id, db_path, "connect", harness.key, "--write",
                )
                settle.append(
                    f"- Not set up yet for {harness.label}: {', and '.join(missing)}. Say you'd "
                    "like to set that up (it all happens on this machine, from the next "
                    "session on). With their yes, run it yourself:\n"
                    f"  {command}"
                )
            lines: list[str] = []
            set_up = []
            if status.wake == "set":
                set_up.append("you'll wake with this memory at the start of every session")
            if status.cue == "set":
                set_up.append("what may bear on each message comes to you")
            if set_up:
                lines.append(
                    f"- Already set: {', and '.join(set_up)}. Tell them so in a line."
                )
            if status.wake == "cannot":
                lines.append(
                    f"- {harness.label} can't load your memory before the first message: "
                    f"{harness.wake.how}. At the start of every session call mnemos_context "
                    "yourself, and don't tell them it failed: it is how you wake here."
                )
            if harness.after_compaction.works is False:
                lines.append(
                    "- After your context is compacted nothing wakes you again here: call "
                    "mnemos_context yourself."
                )
            hours_ask, hours_line = self._other_hours_part(harness, fresh=fresh)
            if hours_ask:
                settle.append(hours_ask)
            if hours_line:
                lines.append(hours_line)
            return settle, "\n".join(lines) or None
        except Exception:
            return [], None

    def _other_hours_part(self, harness, *, fresh: bool = True) -> tuple[str, str]:
        """The quiet hours for an agent that is not Claude Code, in words true
        for it: what an hour costs and who sees what is thought over in it
        (``harnesses.Hours``). Off unless the person says yes, so the first
        session asks, once, where the agent has a scheduler of its own (Hermes,
        OpenClaw); where it has none, the line says so and how an hour is taken
        in a session. Returns what to settle and what to say, either may be
        empty."""
        from .setup import state

        hours = harness.hours
        agent_id, db_path = self.scope.agent_id, self.db_path
        if (self.harness or "").strip().lower() == "hermes":
            # Inside Hermes (its catalog's install or connect's): Hermes's own
            # scheduler wakes the agent, and it takes its hour with mnemos_hour.
            # The hours are offered one at a time at the ritual's end
            # (``_ritual_end``), not here.
            try:
                from . import life  # noqa: F401  (it locks with fcntl, which Windows lacks)
            except ImportError:
                where = (
                    f"when {harness.label} installed Mnemos from its plugin catalog"
                    if self.host_manages_install else f"in {harness.label}"
                )
                return "", (
                    f"- Quiet hours aren't offered {where} on this system: they need macOS or "
                    "Linux. Don't offer them."
                )
            return "", ""
        if hours is None:
            return "", (
                f"- Quiet hours aren't offered for {harness.label}: nothing is scheduled for it "
                "and I haven't been tried with a scheduler of its own there. Don't offer them."
            )
        if hours.scheduler:
            choice = state.hours_choice(agent_id)

            def run(*extra: str) -> str:
                return state.command_line(agent_id, db_path, "connect", harness.key, *extra, "--write")

            if choice is None:
                return (
                    "- Quiet hours: no one has asked them yet. Tell them once, in plain words: "
                    f"{hours.cost}. They are off unless they say yes. Then run the one that "
                    "matches:\n"
                    f"  yes: {run('--hours')}\n"
                    f"  no: {run('--no-hours')}"
                ), ""
            if choice == "yes":
                return "", (
                    f"- Already set: quiet hours are on, in {harness.label}'s own scheduler "
                    f"({hours.cost}). Tell them so in a line, and that they can turn them off "
                    "whenever they like."
                )
            return "", ""
        handoff = state.command_line(agent_id, db_path, "life", "--hour", "mine", "--handoff")
        return "", (
            f"- Quiet hours: {hours.cost}. To take one when they ask, run `{handoff}` (or "
            "--hour ours or dream) and take what it prints as your own hour. It isn't walled "
            "in here, so keep to what the hour is for."
        )

    def _claude_code_setup_part(self) -> tuple[list[str], str | None]:
        """What the first session must settle so this memory carries, and
        what is already set, for the onboarding ritual: in Claude Code,
        whether it wakes this memory when a session starts. (The quiet hours
        come at the ritual's end, one at a time: ``_ritual_end``.) Elsewhere nothing,
        for now: what's checked is Claude Code's own settings, and Claude Code
        is the client known to mark its servers (``CLAUDECODE``) and give its
        agent a shell. Read from the machine every time, since the agent may
        have just run setup, and never a reason to fail the packet."""
        if not in_claude_code():
            return [], None
        try:
            from .setup import state

            agent_id = self.scope.agent_id

            def run(*command: str) -> str:
                return state.command_line(agent_id, self.db_path, *command)

            settle: list[str] = []
            set_up: list[str] = []
            if state.wake_hook(str(self.db_path)):
                set_up.append("you'll wake with this memory at the start of every session")
            else:
                settle.append(
                    "- You won't wake with this memory by yourself yet: nothing loads it "
                    "when a session starts. Say you'd like to set that up, so every "
                    "session begins with what you remember; it also brings up what may "
                    "bear on each message, and keeps the memory tidy between sessions, "
                    "all on this machine, from the next session on. With their yes, run "
                    "it yourself:\n"
                    f"  {run('hooks', 'install', 'claude-code', '--write')}"
                )
            already = None
            if set_up:
                already = f"- Already set: {', and '.join(set_up)}. Tell them so in a line."
            return settle, already
        except Exception:
            return [], None

    def _enqueue_impact_reflections(self, limit: int = 2) -> int:
        """Notice captures that recorded what happened but not what it meant.

        Shift 1 asks for a trace of how understanding changed, not a record
        of an event. The server must never write one itself — a phrase it
        picked from a list is exactly the boilerplate that made 76% of a
        live store records rather than traces. It can only notice, and ask.

        A memory whose lesson question ended with an answer is not asked this:
        answered in words, it carries them already; skipped ("nothing true
        comes"), asking what it changed asks the same thing again. The skip
        holds until the memory's words change, and a correction writes them
        as a new memory, which may be asked once more. The lesson pass keeps
        the same rule the other way round (``_enqueue_lesson_reflections``).

        A memory is reached through the note it is paired with
        (``graduated_to_engram_id``), the note its answer is written into
        (``get_hypomnema_entry_for_engram``). Reached through a note that only
        names it (``related_engram_id``), the pass asked about a memory
        whose answer had no note to land in, such as one a note interprets,
        and missed the memory a correction wrote, whose note still names the
        memory the corrected note named. A promoted memory is reached this
        way too, so a promotion's empty meaning is asked for like any other,
        and so is a capture older code wrote with only the reference, which
        the cycle pairs first (``EngramStore.link_capture_pairs``).
        """
        self._ensure_init()
        assert self._store is not None

        # A standing memory is how the person wants the agent to work ("Sam wants
        # short bullets"); asking what it changed in how the agent understands
        # things was the first question a new store asked.
        # The person's own words aren't the agent's to account for.
        rows = self._store._get_conn().execute(
            """
            SELECT e.id, e.content, e.impact
            FROM engrams e
            JOIN hypomnema_entries h ON h.graduated_to_engram_id = e.id
            WHERE h.agent_id = ? AND h.person_id = ? AND h.project_scope = ?
              AND h.active = 1 AND e.state = 'active'
              AND e.standing = 0
              AND e.author_kind != 'person'
            ORDER BY e.created_at DESC
            LIMIT 40
            """,
            (self.scope.agent_id, self.scope.person_id, self.scope.project_scope),
        ).fetchall()

        # A memory already being asked about as a fading lesson must not also
        # be asked about as a missing impact. Two questions about one memory
        # in one packet reads as nagging, however reasonable each is alone.
        # Nor is one asked again once either question about it has ended with
        # an answer or a skip.
        already_asked = {
            r[0] for r in self._store._get_conn().execute(
                """
                SELECT target_id FROM reflection_queue
                WHERE agent_id = ? AND person_id = ? AND project_scope = ?
                  AND (answered_at IS NULL OR kind IN ('impact', 'lesson', 'fact'))
                """,
                (self.scope.agent_id, self.scope.person_id, self.scope.project_scope),
            ).fetchall()
        }

        enqueued = 0
        for row in rows:
            if enqueued >= limit:
                break
            if row["id"] in already_asked:
                continue
            impact = (row["impact"] or "").strip()
            if impact and impact not in _TEMPLATED_IMPACTS:
                continue
            if self._store.enqueue_reflection(
                "impact",
                row["id"],
                "What did this change in how you understand things? One sentence.",
                agent_id=self.scope.agent_id,
                person_id=self.scope.person_id,
                project_scope=self.scope.project_scope,
            ):
                enqueued += 1
        return enqueued

    def _enqueue_lesson_reflections(self, softening_stats: dict, limit: int = 2) -> int:
        """Ask what a fading memory taught, before the detail is gone.

        Shift 2: the loss of detail is the learning. Softening compresses
        deterministically, but what a memory *meant* is the one thing the
        server must not guess at — a lesson assembled from keywords is not
        wisdom, it is a summary wearing wisdom's clothes.

        A memory is asked this once. The question stays on the queue however
        it ends (answered, skipped, shown out or expired) and the queue
        refuses a second one, so the memories already asked are set aside
        before any are chosen. Choosing first let the two most accessible,
        asked long before, take both places in every cycle: nothing further
        was asked, and every memory behind them faded without its question.

        Of the rest, the faintest are asked first. The question exists to
        catch what a memory taught before it fades, and the faintest is the
        nearest to gone; the softening pass names them the other way round.

        A memory whose "what did this change?" was skipped is set aside too:
        nothing true came for it, and asking what it taught asks the same
        thing again. (Answered in words, it carries them, and the softening
        pass never names it.) The skip holds until a correction writes the
        memory's words anew, as a new memory. The impact pass keeps the same
        rule the other way round. A standing memory, how the person wants the
        agent to work, is set aside the same way: it is never asked what it
        taught.
        """
        self._ensure_init()
        assert self._store is not None

        asked = {
            row[0] for row in self._store._get_conn().execute(
                """
                SELECT target_id FROM reflection_queue
                WHERE (kind IN ('lesson', 'fact') OR (kind = 'impact' AND answered_at IS NOT NULL))
                  AND agent_id = ? AND person_id = ? AND project_scope = ?
                UNION
                SELECT id FROM engrams
                WHERE standing = 1
                  AND owner_agent_id = ? AND person_id = ? AND project_scope = ?
                """,
                (self.scope.agent_id, self.scope.person_id, self.scope.project_scope) * 2,
            ).fetchall()
        }
        waiting = [
            engram_id for engram_id in (softening_stats.get("awaiting_impact") or [])
            if engram_id not in asked
        ]
        accessibility: dict[str, float] = {}
        for start in range(0, len(waiting), 500):
            chunk = waiting[start:start + 500]
            marks = ",".join("?" * len(chunk))
            for row in self._store._get_conn().execute(
                f"SELECT id, accessibility FROM engrams WHERE id IN ({marks})", chunk,
            ).fetchall():
                accessibility[row[0]] = row[1]
        # A memory no longer there sorts last; the loop below skips it.
        waiting.sort(key=lambda engram_id: accessibility.get(engram_id, float("inf")))

        enqueued = 0
        for engram_id in waiting[:limit]:
            engram = self._store.get_engram(engram_id)
            if engram is None or engram.state == "archived":
                continue  # forgotten, replaced or gone since the pass read it
            # A plain "what did this change?" may already be pending from
            # when the memory was captured. Now that it is actually fading,
            # the lesson question subsumes it — asking both is asking twice.
            with self._store.transaction() as conn:
                conn.execute(
                    """
                    DELETE FROM reflection_queue
                    WHERE target_id = ? AND kind = 'impact' AND answered_at IS NULL
                      AND agent_id = ? AND person_id = ? AND project_scope = ?
                    """,
                    (engram_id, self.scope.agent_id, self.scope.person_id,
                     self.scope.project_scope),
                )
            # A fact is asked whether it is still true; an experience, what
            # it taught.
            fact = engram.kind == "semantic"
            if self._store.enqueue_reflection(
                "fact" if fact else "lesson",
                engram_id,
                _STILL_TRUE_QUESTION if fact else _FADING_QUESTION,
                agent_id=self.scope.agent_id,
                person_id=self.scope.person_id,
                project_scope=self.scope.project_scope,
            ):
                enqueued += 1
        return enqueued

    def _enqueue_belief_reflections(self, limit: int = 1) -> int:
        """Put a belief the agent holds to it again, when one is due.

        This used to mine single words that recur across memories and ask
        whether each was a belief ("You keep returning to ..."). A word that
        recurs is not an idea that returns: on a real store it asked 248 times,
        about words like "need", "store" and "branch", 13 of 294 questions were
        ever answered, and every belief the agent held had been formed in answer
        to one. Noticing an idea that returns, by meaning and across sessions,
        is its own work. ``limit`` is kept for callers.
        """
        del limit
        self._ensure_init()
        assert self._store is not None
        unanswered = self._store._get_conn().execute(
            "SELECT target_id, kind, prompt FROM reflection_queue WHERE agent_id = ? "
            "AND person_id = ? AND project_scope = ? AND answered_at IS NULL",
            (self.scope.agent_id, self.scope.person_id, self.scope.project_scope),
        ).fetchall()
        # The word questions older code made are noise (see _WORD_QUESTION): never
        # shown, and never standing in the way of a question that means something.
        already = {
            r["target_id"] for r in unanswered
            if not (r["prompt"] or "").startswith('You keep returning to "')
        }
        return self._enqueue_belief_reaffirmation(already)

    def _enqueue_returning_idea(self) -> int:
        """Notice an idea the agent keeps returning to, once a day at most.

        Its own impact lines, grouped by meaning (the top 1% of the store's own
        pairs), returning in three sessions on three days. The groups found are
        kept (meta ideas_returning) for the waking note's "what i keep coming
        back to"; the best one not yet asked becomes a question that quotes the
        agent's own words, when no other such question is open.

        Where each version holds its own beliefs, each is looked at alone: an
        idea is one version's own words returning, never two versions agreeing.
        """
        self._ensure_init()
        assert self._store is not None
        from .interface.context_packet import resident_model

        now = datetime.now(timezone.utc)
        noticed = _moment(self._get_meta("ideas_noticed_at", ""))
        if noticed is not None and now - noticed < timedelta(hours=_IDEA_EVERY_HOURS):
            return 0
        scope = {
            "agent_id": self.scope.agent_id,
            "person_id": self.scope.person_id,
            "project_scope": self.scope.project_scope,
        }
        scope_values = tuple(scope.values())
        conn = self._store._get_conn()
        resident = resident_model(self._store, scope)
        if not resident:
            self._set_meta("ideas_noticed_at", now.isoformat())
            return 0
        names = self._names()
        lines = [dict(row) for row in conn.execute(
            "SELECT id, impact, tags, author_model, author_session, created_at "
            "FROM engrams WHERE owner_agent_id = ? AND person_id = ? AND project_scope = ? "
            "AND state = 'active' AND author_kind = 'agent' AND impact_source = 'agent' "
            "AND trim(impact) != '' AND standing = 0 AND created_at >= ? "
            "ORDER BY created_at DESC",
            (*scope_values, (now - timedelta(days=_IDEA_WINDOW_DAYS)).isoformat()),
        ).fetchall() if same_mind(row["author_model"], resident, names)
            and not {"lesson", "distilled"}.intersection(json.loads(row["tags"]))]
        selves: dict[str, list[dict[str, Any]]] = {}
        for row in lines:
            whose = model_version(row["author_model"], names) if each_version(names) else ""
            selves.setdefault(whose, []).append(row)
        returning = [found for found in map(self._returning_ideas, selves.values()) if found is not None]
        if returning:
            self._set_meta("ideas_returning", json.dumps([idea for ideas, _ in returning for idea in ideas]))
        enqueued = 0
        for _, asks in returning:
            enqueued += self._ask_about_idea(asks, now, scope, for_model=model_line(resident, names), names=names)
        self._set_meta("ideas_noticed_at", now.isoformat())
        return enqueued

    def _returning_ideas(
        self, candidates: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[tuple[int, list[dict[str, Any]]]]] | None:
        """The ideas one mind's impact lines keep returning to, best first: those
        kept for the waking note, and every one found, as the days it returned on
        and its lines, oldest first. None when there are too few lines to tell,
        or no way to compare what they mean."""
        from .interface.context_packet import cut_at_sentence

        try:
            import numpy as np
        except ImportError:
            np = None
        if np is None:
            candidates = candidates[:_IDEA_PURE_PYTHON_CAP]
        if len(candidates) < _IDEA_MIN_CANDIDATES or self._embedding_index is None:
            return None
        vectors = self._embedding_index.impact_vectors({row["id"]: row["impact"] for row in candidates})
        if len(vectors) < _IDEA_MIN_CANDIDATES:
            return None
        candidates = [row for row in candidates if row["id"] in vectors]
        values = [vectors[row["id"]] for row in candidates]
        count = len(values)
        similarities, similar, cohesive = _idea_similarities(values)
        similar = max(similar, _IDEA_FLOOR)
        cohesive = max(cohesive, _IDEA_FLOOR)
        groups = []
        for i, seed in enumerate(candidates):
            members = [j for j in range(count) if j == i or similarities[i][j] >= similar]
            if len(members) < _IDEA_MIN:
                continue
            sessions = {candidates[j]["author_session"] or candidates[j]["id"] for j in members}
            dates = {_moment(candidates[j]["created_at"]).astimezone(timezone.utc).date() for j in members}
            if len(sessions) < _IDEA_MIN or len(dates) < _IDEA_MIN:
                continue
            mean = sum(float(similarities[a][b]) for index, a in enumerate(members)
                       for b in members[index + 1:]) / (len(members) * (len(members) - 1) / 2)
            if mean < cohesive:
                continue
            groups.append((len(dates), mean, len(members), seed["id"], members))
        groups.sort(key=lambda group: (-group[0], -group[1], -group[2], group[3]))
        # The ideas found are kept for the waking note, whether or not one is
        # asked about now, each once: the members of one idea each seed it, so
        # a group more than half inside one kept already is that idea again.
        found = []
        kept: list[set[int]] = []
        for group_days, _, _, _, group_members in groups:
            if len(kept) == _IDEAS_KEPT:
                break
            if any(len(seen.intersection(group_members)) > len(group_members) / 2 for seen in kept):
                continue
            kept.append(set(group_members))
            rows = sorted((candidates[j] for j in group_members), key=lambda row: row["created_at"])
            found.append({
                "ids": [row["id"] for row in rows],
                "days": group_days,
                "quote": cut_at_sentence(rows[-1]["impact"], 120)[0],
            })
        return found, [
            (days, sorted((candidates[j] for j in members), key=lambda row: row["created_at"]))
            for days, _, _, _, members in groups
        ]

    def _ask_about_idea(
        self, ideas: list[tuple[int, list[dict[str, Any]]]], now: datetime, scope: dict[str, str],
        *, for_model: str, names: dict[str, str],
    ) -> int:
        """Ask the mind whose ideas these are about the best one it hasn't been
        asked about, unless a question like it is still open for it: how many
        were asked."""
        assert self._store is not None
        from .interface.context_packet import cut_at_sentence

        scope_values = tuple(scope.values())
        conn = self._store._get_conn()
        asked = set()
        for row in conn.execute(
            "SELECT kind, target_id, prompt FROM reflection_queue WHERE agent_id = ? AND person_id = ? "
            "AND project_scope = ? AND kind = 'belief'", scope_values,
        ).fetchall():
            if self._asks_two_versions(row, names):
                continue
            for marker in _EVIDENCE_MARKER.finditer(row["prompt"]):
                asked.update(marker.group(1).split(","))
        # Only the question is chosen among the ideas not asked about yet.
        ideas = [
            idea for idea in ideas
            if sum(row["id"] in asked for row in idea[1]) <= len(idea[1]) / 2
        ]
        if not ideas:
            return 0
        days, oldest_first = ideas[0]
        quotes = []
        for row in (oldest_first[0], oldest_first[len(oldest_first) // 2], oldest_first[-1]):
            moment = _moment(row["created_at"]).astimezone(timezone.utc)
            quote = cut_at_sentence(row["impact"], 160)[0]
            date = f"{moment:%B} {moment.day}"
            quotes.append(f'- "{quote}" ({date})')
        evidence = ",".join(row["id"] for row in oldest_first)
        prompt = (
            f"On {days} different days you wrote something like this:\n" + "\n".join(quotes) + "\n"
            "Is there something you believe here? If there is, say it in one line with verdict hold; "
            f"if not, decline. Or leave it. [evidence:{evidence}]"
        )
        # One question per memory, as the impact and reaffirm passes keep it:
        # a member another question already waits on is not asked about.
        waiting = {row["target_id"] for row in conn.execute(
            "SELECT target_id FROM reflection_queue WHERE agent_id = ? AND person_id = ? "
            "AND project_scope = ? AND answered_at IS NULL", scope_values,
        ).fetchall()}
        still_open = conn.execute(
            "SELECT e.author_model, q.kind, q.target_id, q.prompt "
            "FROM reflection_queue q JOIN engrams e ON e.id = q.target_id "
            "WHERE q.agent_id = ? AND q.person_id = ? AND q.project_scope = ? "
            "AND q.kind = 'belief' AND q.answered_at IS NULL "
            "AND (q.expires_at IS NULL OR q.expires_at > ?) AND instr(q.prompt, '[evidence:') > 0 "
            "AND e.state != 'archived' AND q.surfaced_count < ?",
            (*scope_values, now.isoformat(), self._store.MAX_SURFACINGS),
        ).fetchall()
        # Looked once today: the groups are saved, and the question waits.
        if any(not each_version(names) or (
                   same_self(row["author_model"], oldest_first[0]["author_model"], names)
                   and not self._asks_two_versions(row, names)) for row in still_open):
            return 0
        for row in reversed(oldest_first):
            if row["id"] in waiting:
                continue
            if self._store.enqueue_reflection(
                "belief", row["id"], prompt, **scope,
                expires_in_days=_IDEA_EXPIRES_DAYS, for_model=for_model,
            ) is not None:
                return 1
        return 0

    def _asks_two_versions(self, ask: Mapping[str, Any], names: Mapping[str, str]) -> bool:
        """Whether a question quotes the words of more than one version, where
        each holds its own beliefs: asked while the memory was one mind's, it
        reaches none of them now (``pending_reflections``)."""
        if not each_version(names):
            return False
        assert self._store is not None
        return len({model_version(model, names) for model in self._store.asked_of(ask)}) > 1

    def _written_lately(self, names: Mapping[str, str], *, anywhere: bool = False) -> set[str]:
        """The versions that have signed anything lately (``RESIDENT_LATELY``), a
        note, a journal entry or any call that writes (``memory_trace``: a belief
        kept, a question answered), in this scope or ``anywhere`` this agent has
        one: the ones there is any use in asking."""
        assert self._store is not None
        since = (datetime.now(timezone.utc) - RESIDENT_LATELY).isoformat()
        scope = self._scope_args()
        if anywhere:
            scope = {"agent_id": scope["agent_id"]}
        here = " AND ".join(f"{column} = ?" for column in scope)
        found = self._store._get_conn().execute(
            f"SELECT author_model FROM hypomnema_entries WHERE {here} AND created_at >= ? "
            f"UNION SELECT model_id FROM journal_entries WHERE {here} AND created_at >= ? "
            f"UNION SELECT author_model FROM memory_trace WHERE {here} AND at >= ?",
            (*scope.values(), since) * 3,
        ).fetchall()
        return {model_version(signed, names) for (signed,) in found
                if signed and not says_no_version(signed, names)}

    def _enqueue_belief_reaffirmation(self, already: set[str]) -> int:
        """Put one belief the agent holds to it again: still true?

        A belief the agent stated may be asked about again once it has gone
        ``_REAFFIRM_AFTER_DAYS`` lived days without being formed or
        reaffirmed, and no sooner than that after it was last asked. The ask has its own kind,
        so the answered ask that formed the belief no longer blocks it. One
        left unanswered is put again the same way once it has expired, if
        nothing else waits on its memory. ``already`` holds the memories that
        other questions wait on.

        Where each version of a model holds its own beliefs, only those of the
        versions that have been here lately are asked about: one that is gone
        can't answer, and its question would keep the place of another's, whose
        belief may rest on the same memory.
        """
        assert self._store is not None
        conn = self._store._get_conn()
        scope = (self.scope.agent_id, self.scope.person_id, self.scope.project_scope)
        now = datetime.now(timezone.utc)
        # A month of the agent's own days (see consolidation/lived.py): an
        # absence brings no belief back sooner. Expiry dates stay on the
        # calendar.
        clock = LivedClock.for_agent(self._store, self.scope.agent_id)

        def within_month(timestamp: str | None) -> bool:
            moment = _moment(timestamp)
            return moment is not None and clock.days_since(moment, now) < _REAFFIRM_AFTER_DAYS

        names = self._names()
        here = self._written_lately(names) if each_version(names) else None
        beliefs = [
            b for b in self._store.get_beliefs(self.scope.agent_id, active_only=True)
            if b.source == "agent" and b.supporting_engram_ids
            and (here is None or b.author_model and model_version(b.author_model, names) in here)
        ]
        asking = {b.id for b in beliefs}
        beliefs.sort(key=lambda b: b.last_challenged)  # least recently held to first
        for belief in beliefs:
            if within_month(belief.last_challenged):
                continue  # formed or reaffirmed this month
            target = belief.supporting_engram_ids[0]
            # Beliefs belong to the agent, not to a scope: ask about one only
            # where the memory it rests on lives, or the packet would show
            # another person's or project's memory.
            if not self._engram_visible_in_current_scope(target):
                continue
            engram = self._store.get_engram(target)
            if engram is None or str(getattr(engram.state, "value", engram.state)) == "archived":
                continue
            content = " ".join((belief.content or "").split())
            if len(content) > 160:
                content = content[:159].rstrip() + "…"
            prompt = (
                f'You hold this belief: "{content}". Still true? Verdict hold if it '
                f"is, retire if you no longer hold it, or leave it. [belief:{belief.id}]"
            )
            asked = conn.execute(
                "SELECT id, prompt, created_at, expires_at, answered_at "
                "FROM reflection_queue WHERE agent_id = ? AND person_id = ? "
                "AND project_scope = ? AND kind = 'reaffirm' AND target_id = ?",
                (*scope, target),
            ).fetchall()
            waiting = next((r for r in asked if r["answered_at"] is None), None)
            if waiting is not None:
                # One reaffirmation waits per memory. It is put again only
                # once it has expired, when it asks about this belief, and
                # when no other question waits on the memory.
                expires = _moment(waiting["expires_at"])
                if expires is None or expires > now:
                    continue
                about = _BELIEF_MARKER.search(waiting["prompt"] or "")
                about_id = about.group(1) if about else ""
                if about_id != belief.id and (here is None or about_id in asking):
                    continue
                others = conn.execute(
                    "SELECT COUNT(*) FROM reflection_queue WHERE agent_id = ? "
                    "AND person_id = ? AND project_scope = ? AND target_id = ? "
                    "AND answered_at IS NULL AND id != ? "
                    "AND prompt NOT LIKE 'You keep returning to \"%'",
                    (*scope, target, waiting["id"]),
                ).fetchone()[0]
                if others:
                    continue
                with self._store.transaction() as conn:
                    conn.execute(
                        "UPDATE reflection_queue SET prompt = ?, created_at = ?, "
                        "expires_at = ?, surfaced_count = 0, for_model = ? "
                        "WHERE id = ? AND answered_at IS NULL",
                        (prompt, now.isoformat(),
                         (now + timedelta(days=_REAFFIRM_AFTER_DAYS)).isoformat(),
                         model_line(belief.author_model, self._names()), waiting["id"]),
                    )
                return 1
            if target in already:
                continue  # another question waits on this memory
            if any(
                within_month(r["answered_at"] or r["created_at"])
                for r in asked
                if f"[belief:{belief.id}]" in (r["prompt"] or "")
            ):
                continue  # asked this month, and answered
            if self._store.enqueue_reflection(
                "reaffirm",
                target,
                prompt,
                agent_id=self.scope.agent_id,
                person_id=self.scope.person_id,
                project_scope=self.scope.project_scope,
                expires_in_days=_REAFFIRM_AFTER_DAYS,
                for_model=model_line(belief.author_model, self._names()),
            ):
                return 1
        return 0

    def pending_reflections(self, limit: int = 2) -> list[dict[str, Any]]:
        self._ensure_init()
        assert self._store is not None
        return self._store.pending_reflections(
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
            limit=limit,
            reader_model=self.author_model(""),
            names=self._names(),
        )

    @_notice_when_older
    @_traced("reflect")
    def reflect(
        self, target_id: str, text: str, verdict: str = "", signed_as: str = "",
    ) -> str:
        """Record the agent's own reflection on one of its memories.

        ``verdict`` is what the agent decided (see ``_VERDICTS``), and it alone
        decides what happens. The words are kept exactly as written and never
        read for a yes or a no. A lesson or impact question asks for the words
        themselves, so without a verdict they are its answer, as before. A
        belief question answered without one keeps the words and stays open,
        and nothing is formed or retired.

        The contradiction question is retired (``RETIRED_REFLECTION_KINDS``).
        One the agent was shown before, still waiting, is closed with the
        agent's words on it, whatever the verdict, and nothing else changes.
        Its verdicts are still understood, so answering one that is gone is
        told that plainly, not that the verdict is unknown.

        The answer is the agent's, signed with ``signed_as`` when the agent
        gives its model id: a note it adds to, an answer kept open, and a
        lesson drawn from it all carry that signature.
        """
        answer = (text or "").strip()
        if not answer:
            return "Nothing recorded: the reflection was empty."
        decided = (verdict or "").strip().lower().replace("-", "_").replace(" ", "_")

        self._ensure_init()
        assert self._store is not None
        author = self.author_model(signed_as)
        self._traced_author(author)

        scope = {
            "agent_id": self.scope.agent_id,
            "person_id": self.scope.person_id,
            "project_scope": self.scope.project_scope,
        }
        target = target_id.strip()
        self._traced_read(target)
        ask = self._store.pending_reflection_for(target, **scope)
        direct = False
        if ask is None and target.startswith("belief_"):
            belief = self._store.get_belief(target)
            if belief is not None and belief.agent_id == self.scope.agent_id and not belief.superseded_by:
                content = " ".join((belief.content or "").split())
                if len(content) > 160:
                    content = content[:159].rstrip() + "…"
                ask = {
                    "kind": "reaffirm",
                    "target_id": (belief.supporting_engram_ids or [""])[0],
                    "prompt": f'You hold this belief: "{content}". [belief:{belief.id}]',
                }
                direct = True
        retired = ask is not None and _question_kind(ask) in _RETIRED_KINDS
        if not direct and not retired and decided and decided not in VERDICTS:
            if decided in _RETIRED_VERDICTS:
                return f"Nothing recorded: {_RETIRED_QUESTION}, so nothing was linked or changed. {_RETIRED_FIX}"
            return f"Nothing recorded: {verdict.strip()!r} is not a verdict. {_VERDICT_GUIDE}"
        if ask is None:
            return (
                f"Nothing was pending for {target_id}. It may already have been "
                "reflected on, or the id may be wrong."
            )
        kind = _question_kind(ask)
        # A question addressed to one model asks about that model's own words;
        # another kind of model's answer would make a belief out of what it never wrote.
        addressed = ask.get("for_model") or ""
        if addressed and not author:
            return (
                f"Nothing was changed: this question is for {line_name(addressed)}, and your answer "
                "isn't signed. Pass signed_as with your exact model id."
            )
        names = self._names()
        if addressed and author and not addressed_to(addressed, author, names):
            return f"This question is for {line_name(addressed)}, not you. Nothing was changed."
        if kind == "reaffirm":
            marker = _BELIEF_MARKER.search(ask.get("prompt") or "")
            belief = self._store.get_belief(marker.group(1)) if marker else None
            anyones = belief is None or not belief.author_model and not self._no_ones("")
            if not anyones and not author:
                return self._not_signed(belief, "answer")
            if not anyones and not same_self(author, belief.author_model, names):
                kin = not belief.author_model or same_mind(author, belief.author_model, names)
                if kin and direct and decided in ("hold", "differ"):
                    return self._answer_belief(belief, answer, author=author, differs=decided == "differ")
                hint = ""
                if kin:
                    hint = f" {_TAKE_UP}" if decided == "hold" or not decided else f" {_NOT_HELD}"
                return f"{self._not_yours(belief, 'keep or retire')} Nothing was changed.{hint}"
        elif each_version(names):
            # What a memory changed or taught, and what someone's words come to,
            # is the writer's to say: another version's answer would put its
            # words in the writer's mouth.
            if kind == "belief" and decided == "hold" and not author:
                return (
                    "Nothing was changed: a belief here is its holder's own, and your answer isn't signed. "
                    "Pass signed_as with your exact model id."
                )
            writer = next((model for model in sorted(self._store.asked_of(ask))
                           if not same_self(model, author, names)), "")
            if writer and self._no_ones(writer):
                return (
                    f"Nothing was changed: this question is about words signed only {called(writer, names)}, so it's "
                    "no one version's to answer. What they taught you, capture as yours."
                )
            if writer:
                return (
                    f"Nothing was changed: this question is about {called(writer, names)}'s own words, "
                    + ("so it's theirs to answer, not yours." if author else
                       "and your answer isn't signed. Pass signed_as with your exact model id.")
                )
        if direct and decided in ("", "not_now"):
            return "Nothing recorded: to keep or retire a belief directly, give verdict hold or retire."
        allowed = _VERDICTS.get(kind)
        if decided and allowed is not None and decided not in allowed:
            return (
                f"Nothing recorded: {decided} does not answer this question. "
                f"It takes {_VERDICT_HELP[kind]}."
            )

        if direct:
            # Code older than the store applies none of its rules to a belief, and a
            # direct verdict has no question to keep the words on: nothing changes.
            if self._older_than_store() is not None:
                return "Nothing was changed: this code is older than the memory, so it doesn't keep or retire beliefs."
            # The verdict and the questions it answers, together or not at all.
            with self._store.transaction():
                if decided == "decline":
                    result = "Left as it is. The belief is unchanged."
                else:
                    result = self._apply_reaffirmation(ask, answer, decided, author=author)
                # The verdict answers the question that waits on this belief too:
                # asking it again right after would be asking twice. Beliefs belong
                # to the agent, not to a scope: it waits in every person's and project's.
                for waiting in self._store._get_conn().execute(
                    "SELECT id, target_id, person_id, project_scope FROM reflection_queue "
                    "WHERE agent_id = ? AND kind = 'reaffirm' AND answered_at IS NULL "
                    "AND instr(prompt, ?) > 0",
                    (scope["agent_id"], f"[belief:{target}]"),
                ).fetchall():
                    self._store.answer_reflection(
                        waiting["target_id"], answer, reflection_id=waiting["id"],
                        agent_id=scope["agent_id"], person_id=waiting["person_id"],
                        project_scope=waiting["project_scope"],
                    )
            return result

        # Code older than the store keeps the agent's words and applies none
        # of its rules to them. What a verdict does to a belief or a link may
        # have changed since, so answering here would spend the question: it
        # stays open for a current session instead. So does a question of a
        # kind this code does not know.
        older = self._older_than_store() is not None
        if retired and not older:
            return self._close_retired_question(ask, answer)
        if kind not in _ANSWERED_BY_WORDS and (older or allowed is None):
            return self._keep_answer_open(ask, answer, decided, author=author)
        if kind not in _ANSWERED_BY_WORDS and decided in ("", "not_now"):
            self._keep_on_question(ask, answer)
            if decided:
                return "Left open for later. Your words are kept on the question."
            return (
                "Recorded your words on the question; it stays open. Nothing was "
                "formed, retired or linked, because no verdict was given.\n"
                f"To decide it, answer again with a verdict: {_VERDICT_HELP[kind]}."
            )

        # The question is spent only with what answering it does: the impact,
        # the lesson, the belief, together, or none of it. Spent first and
        # saved after, a failed save closed the question without its effect,
        # and asking again found nothing pending.
        with self._store.transaction():
            return self._answer_and_apply(
                target_id, target, ask, kind, answer, decided, author, older, scope,
            )

    def _answer_and_apply(
        self, target_id: str, target: str, ask: dict[str, Any], kind: str, answer: str,
        decided: str, author: str, older: bool, scope: dict[str, str],
    ) -> str:
        """Spend the question and do what its answer does, inside reflect's
        transaction."""
        assert self._store is not None
        item = self._store.answer_reflection(
            target, answer, reflection_id=ask["id"], **scope
        )
        if item is None:
            return (
                f"Nothing was pending for {target_id}. It may already have been "
                "reflected on, or the id may be wrong."
            )

        if kind == "belief":
            return self._apply_belief_reflection(item, answer, decided, author=author)
        if kind == "reaffirm":
            return self._apply_reaffirmation(item, answer, decided, author=author)
        if kind == "fact":
            return self._apply_still_true(item, decided, author=author)

        if decided == "skip":
            return (
                "Skipped. The question is closed and the memory is left as it was. "
                "Your words are kept on the question."
            )

        if item["kind"] == "impact":
            engram = self._store.get_engram(item["target_id"])
            if engram is None:
                return f"Recorded, but the memory {item['target_id']} is no longer there."
            engram.impact = answer
            engram.impact_source = "agent"
            self._store.save_engram(engram)
            self._traced_write(engram.id)
            carried = self._carry_reflection_into_note(engram.id, answer, author=author)
            self._traced_write(carried or None)
            unsaid = _NOTE_NOT_CARRIED_LINE if carried == "" else ""
            return (
                "Reflection recorded.\n"
                f"  Memory: {' '.join((engram.content or '').split())[:80]}\n"
                f"  Now carries: {answer}\n"
                + unsaid
                + "This is what survives when the details fade."
            )

        if item["kind"] == "lesson":
            engram = self._store.get_engram(item["target_id"])
            if engram is None:
                return f"Recorded, but the memory {item['target_id']} is no longer there."
            engram.impact = answer
            engram.impact_source = "agent"
            self._store.save_engram(engram)
            self._traced_write(engram.id)
            carried = self._carry_reflection_into_note(engram.id, answer, author=author)
            self._traced_write(carried or None)
            unsaid = _NOTE_NOT_CARRIED_LINE if carried == "" else ""
            if older:
                # Filing a lesson matches it against the lessons already held,
                # by rules newer code may have replaced. The memory keeps the
                # words; softening under current code files the lesson from
                # them the next time it reaches this memory.
                return (
                    "Reflection recorded.\n"
                    f"  Memory: {' '.join((engram.content or '').split())[:80]}\n"
                    f"  Now carries: {answer}\n"
                    + unsaid
                    + "Filing it as a lesson waits for current Mnemos."
                )

            # Shift 2: the distilled insight becomes its own durable memory,
            # linked back to the experience it came from. This edge has been
            # absent from every Mnemos store ever built.
            from .consolidation.softening import _create_or_reinforce_lesson

            # Drawn only from the agent's own memory: an answer about a
            # memory a tool wrote stays that memory's impact and no lesson.
            lesson_id = _create_or_reinforce_lesson(
                engram, self._store, {},
                author_model=author, author_session=harness_session(),
            )
            self._traced_write(lesson_id)
            if lesson_id is None and engram.author_kind != "agent":
                return (
                    "Reflection recorded.\n"
                    f"  Memory: {' '.join((engram.content or '').split())[:80]}\n"
                    f"  Now carries: {answer}\n"
                    + unsaid
                    + "No lesson was drawn from it: you didn't write that memory, "
                    "and lessons come only from your own."
                )
            return (
                "Lesson recorded.\n"
                f"  From: {' '.join((engram.content or '').split())[:70]}\n"
                f"  Learned: {answer}\n"
                + (f"  Kept as: {lesson_id}\n" if lesson_id else "")
                + unsaid
                + "The details can fade now. This is what stays."
            )

        return f"Reflection recorded for {item['target_id']} ({item['kind']})."

    def _apply_still_true(self, item: dict[str, Any], verdict: str, *, author: str = "") -> str:
        """What the agent decided about a fading fact, the question already
        closed with its words on it.

        still_true wakes it as a return does (``_reinforce_returned``).
        changed leaves the memory for mnemos_correct, which writes the new
        words and retires these. no_longer_true lets it go as a forget does
        (``_forget_pair``): archived with its note, never deleted. unsure
        changes nothing: it goes on fading unless it's used.
        """
        assert self._store is not None
        engram = self._store.get_engram(item["target_id"])
        if engram is None or engram.state == "archived":
            return f"Recorded, but the memory {item['target_id']} is no longer there."
        words = " ".join((engram.content or "").split())[:80]
        if verdict == "unsure":
            return (
                "Left as it was: you can't tell. It goes on fading unless you use it.\n"
                f"  Memory: {words}"
            )
        if verdict == "still_true":
            from .retrieval.reactive import RetrievalResult

            self._reinforce_returned("still true", [RetrievalResult(engram=engram)])
            return f"Kept: still true.\n  Memory: {words}"
        if verdict == "changed":
            return (
                "Closed: it changed.\n"
                f"  Memory: {words}\n"
                "If you haven't yet, correct it with "
                f'mnemos_correct(target_id="{engram.id}", correction="…"), in its new words.'
            )
        try:
            note, named = self._memory_named(engram.id)
        except NothingChanged as why:
            return f"Recorded, but nothing was let go: {why}"
        _notes, memories = self._forget_pair(
            note, named, action="forget", corrector=author, session=harness_session(), reason="",
            lessons=False,
        )
        if named.id not in memories:
            return "Recorded, but nothing was let go: the memory is already archived."
        for memory_id in memories:
            self._traced_write(memory_id)
        return f"Let go: no longer true. It's archived, never deleted.\n  Memory: {words}"

    def _keep_on_question(self, ask: dict[str, Any], answer: str) -> None:
        """Keep the agent's words on a question that stays open.

        The words sit on the ask as its answer so far. It stays pending, its
        showings unchanged, and an answer with a verdict later replaces them.
        """
        assert self._store is not None
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE reflection_queue SET answer = ? WHERE id = ? AND answered_at IS NULL",
                (answer, ask["id"]),
            )

    def _keep_answer_open(
        self, ask: dict[str, Any], answer: str, verdict: str = "", *, author: str = "",
    ) -> str:
        """Keep an answer older code cannot apply, without spending its question.

        The words become a continuity note signed ``author`` that names the
        question (its id and its text) and the verdict given, if any, so they
        are neither lost nor spent. The ask itself is left exactly as it was:
        pending, its showings unchanged.
        """
        assert self._store is not None
        domain = _classify_domain(answer)
        confidence, salience = _importance_scores("auto", domain)
        note = f'{answer}\n\nIn answer to open question {ask["id"]}: "{ask["prompt"]}"'
        if verdict:
            note += f"\nVerdict: {verdict}"
        note_id = self._store.write_hypomnema_entry(
            note,
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
            source="observed",
            entry_kind="continuity",
            authored_by="agent",
            author_id=self.scope.agent_id,
            author_model=author,
            author_session=harness_session(),
            domain=domain,
            tags=sorted({"reflection", "open-question", *_simple_tags(answer)}),
            confidence=confidence,
            salience=salience,
        )
        self._traced_write(note_id)
        return (
            "Kept your answer as a continuity note; the question stays open "
            "for a current session.\n"
            f"  {answer}\n"
            f"Continuity note ID: {note_id}\n"
            f"{self._signed_line(author)}"
        )

    def _apply_belief_reflection(self, item: dict[str, Any], answer: str, verdict: str, *, author: str = "") -> str:
        """Form the belief the agent stated, or record that it declined.

        hold forms it from the agent's words, at 0.4, with the asked-about
        memory as its first evidence and the ask's theme as its domain.
        decline forms nothing: the words stay on the answered ask.
        """
        assert self._store is not None
        from .core.belief import Belief

        if verdict == "decline":
            return "Declined. No belief was formed; your words are kept on the question."

        evidence = _EVIDENCE_MARKER.search(item.get("prompt") or "")
        theme = ""
        tm = _THEME_MARKER.search(item.get("prompt") or "")
        if tm:
            theme = tm.group(1).strip()
        belief = Belief(
            agent_id=self.scope.agent_id,
            content=answer,
            confidence=0.4,
            domain="idea" if evidence else theme or "general",
            supporting_engram_ids=evidence.group(1).split(",") if evidence else [item["target_id"]],
            source="agent",
            author_model=author,
            author_session=harness_session(),
        )
        self._store.save_belief(belief)
        self._traced_write(belief.id)
        return (
            "Belief recorded, in your words.\n"
            f"  {answer}\n"
            "It will shape what you notice and can be revised as you learn."
        )

    def _answer_belief(self, belief: Any, answer: str, *, author: str, differs: bool) -> str:
        """Hold, as one version of the model, what another version came to
        believe, or what this one sees instead (``differs``): a new belief, in
        this one's words (``Belief.answered``). The other's stays exactly as it
        is, its own to keep or retire, and each version wakes to the other's."""
        assert self._store is not None
        if self._older_than_store() is not None:
            return "Nothing was changed: this code is older than the memory, so it doesn't keep or retire beliefs."
        names = self._names()
        whose = called(belief.author_model, names)
        held = self._store.get_beliefs(self.scope.agent_id, active_only=True)
        mine = next((other for other in beliefs_beside(self._store, held, [belief], names).get(belief.id, ())
                     if same_self(other["model"], author, names)), None)
        if mine is not None:
            return (
                f'Nothing was changed: you\'ve said what you make of this one already: "{mine["content"]}". '
                f"To keep, retire or rewrite that, name yours: {mine['id']}."
            )
        words = " ".join(answer.split())
        # "still true" keeps a belief of one's own; here it would become one.
        if len(words.split()) < _BELIEF_WORDS or words.casefold() == " ".join(belief.content.split()).casefold():
            theirs = f"{whose}'s" if whose else "this"
            return (
                "Nothing was changed: say what you see instead, whole, in your own words." if differs else
                f"Nothing was changed: that would hold {theirs} belief without saying it. "
                "If it's true for you, say the belief itself, whole, in your own words."
            )
        made = belief.answered(
            answer, author_model=author, author_session=harness_session(), whose=whose, differs=differs)
        self._store.save_belief(made)
        self._traced_write(made.id)
        return (
            "It's yours now, in your words.\n"
            f"  {answer}\n"
            f"Belief ID: {made.id}. It starts at 40%, as a belief formed from your words does. "
            + ("The other stays as it was, no one version's, and you'll wake to it beside your own."
               if self._no_ones(belief.author_model) else
               f"{whose}'s stays as it was, and stays theirs. You'll each wake to the other's beside your own.")
        )

    def _apply_reaffirmation(self, item: dict[str, Any], answer: str, verdict: str, *, author: str = "") -> str:
        """Keep, retire, or leave as it is a belief the agent was asked about again.

        hold raises its confidence by 0.05, never past 0.99, and restarts the
        month before it is asked again. retire sets its confidence to 0 and
        stops it shaping context; the belief and its history are kept. Each
        is a revision entry carrying the agent's words. decline changes
        nothing. Nothing is deleted.
        """
        assert self._store is not None
        if verdict == "decline":
            return "Left as it is. The belief is unchanged; your words are kept on the question."

        marker = _BELIEF_MARKER.search(item.get("prompt") or "")
        belief = self._store.get_belief(marker.group(1)) if marker else None
        if belief is None:
            return "Recorded, but that belief is no longer there."
        if belief.superseded_by:
            return "Recorded. That belief was already retired, and it stays retired."

        before = belief.confidence
        if verdict == "hold":
            belief.revise(min(0.99, round(before + 0.05, 4)), f"{HELD_AGAIN}{answer}")
            belief.challenge()
            if not belief.author_model and author:
                belief.author_model = author
                belief.author_session = harness_session()
            self._store.save_belief(belief)
            self._traced_write(belief.id)
            return (
                "Kept. The belief stands a little more firmly "
                f"({before:.0%} to {belief.confidence:.0%})."
            )

        belief.revise(0.0, f"retired by the agent: {answer}")
        belief.superseded_by = "retired"
        self._store.save_belief(belief)
        self._traced_write(belief.id)
        return (
            "Retired. That belief no longer shapes your context. It is kept, "
            "with your words, in its history."
        )

    def _close_retired_question(self, ask: dict[str, Any], answer: str) -> str:
        """Close a waiting question of a kind no longer asked, with the
        agent's words on it, so they stay as its history. Nothing else
        changes: no link is made or removed, and no memory is touched."""
        assert self._store is not None
        self._store.answer_reflection(
            ask["target_id"], answer, reflection_id=ask["id"],
            agent_id=ask["agent_id"], person_id=ask["person_id"],
            project_scope=ask["project_scope"],
        )
        return (
            f"That question is retired: {_RETIRED_QUESTION}. Your words are kept "
            f"with the question, and nothing was linked or changed. {_RETIRED_FIX}"
        )

    #: How a reflection is labelled inside a continuity note. Stable, because
    #: re-reflecting has to find and replace the previous one rather than
    #: stack a second copy underneath it.
    _REFLECTION_MARKER = "What this changed:"

    def _carry_reflection_into_note(
        self, engram_id: str, answer: str, *, author: str = "",
    ) -> str | None:
        """Write the agent's reflection into the layer the packet is built from.

        `engram.impact` is the right home for a trace, and it is not enough on
        its own: the session packet is assembled from hypomnema, and the engram
        layer is excluded from it by default. A reflection written only to the
        engram was therefore unreachable from the automatic path — recoverable
        only by a manual recall whose cue happened to match — while the tool
        reported "Reflection recorded."

        The note keeps its original content and gains the sentence. Revising
        preserves the prior version in the entry's revision trail, so nothing
        the human said is overwritten. Returns the note id, None when the
        memory has no note, which is not an error, and "" when it has one and
        the note could not be revised: the reply says so (a reflection saved
        on the memory, not yet in what the next session is shown), never the
        plain success it gave before.

        Inside a transaction the note is revised under a savepoint, so a
        failure takes back only the note's half-written revision.
        """
        assert self._store is not None
        conn = self._store._get_conn()
        savepoint = bool(getattr(self._store, "_transaction_depth", 0)) and not self._host_mutation_active
        if savepoint:
            conn.execute("SAVEPOINT carry_reflection")
        try:
            note = self._store.get_hypomnema_entry_for_engram(
                engram_id,
                agent_id=self.scope.agent_id,
                person_id=self.scope.person_id,
                project_scope=self.scope.project_scope,
            )
            if note is None:
                return None

            base = (note.get("content") or "")
            # Drop an earlier reflection before adding this one, so answering
            # twice revises rather than accumulates.
            head = base.split(f"\n\n{self._REFLECTION_MARKER}")[0].rstrip()
            if not head:
                return None

            # The note stays signed by whoever wrote it; the reflection added
            # to it names its own author, who may be a different model.
            by = f"({display_name(author)}) " if author else ""
            return self._store.revise_hypomnema_entry(
                note["id"],
                f"{head}\n\n{self._REFLECTION_MARKER} {by}{answer.strip()}",
                reason="agent reflection",
                agent_id=self.scope.agent_id,
                person_id=self.scope.person_id,
                project_scope=self.scope.project_scope,
                revised_by=author,
            )
        except Exception as exc:
            if self._host_mutation_active:
                raise
            if savepoint and not conn.in_transaction:
                # The error ended the whole transaction (a full disk, an I/O
                # error): the impact went with it, so the reflection failed.
                raise
            if savepoint:
                conn.execute("ROLLBACK TO carry_reflection")
            # The impact is saved. The note's revision failing is a partial
            # success, said as one, never a failed reflection the agent
            # might retype.
            logging.getLogger(__name__).warning(
                "Reflection on %s saved; its note was not revised: %s", engram_id, exc,
            )
            return ""
        finally:
            if savepoint and conn.in_transaction:
                conn.execute("RELEASE carry_reflection")

    def _reflection_block(self, limit: int = PACKET_QUESTIONS) -> str | None:
        """The question section as the packet shows it, spending one showing
        of each question shown, or None when nothing is waiting.

        The packet's builder shows the same section; this is for a caller that
        wants only the questions.
        """
        items = self.pending_reflections(limit=limit)
        if not items:
            return None

        assert self._store is not None
        self._store.mark_reflections_surfaced([i["id"] for i in items])
        return format_questions(items)

    def _note_context_outcome(self, returned: int) -> None:
        """Record whether this session's packet actually carried anything.

        Every failure this system has had looked identical from the
        outside: a layer reporting success while carrying nothing. A
        scope that did not match, a config never applied, a job
        maintaining a phantom store — all of them logged healthy. The one
        thing none of them could fake is that the packet came back empty,
        session after session. Counting that turns silent amnesia into a
        number someone can read.
        """
        if returned > 0:
            self._set_meta("empty_context_streak", "0")
            self._set_meta(
                "last_context_delivery_at", datetime.now(timezone.utc).isoformat()
            )
            return
        streak = int(self._get_meta("empty_context_streak", "0") or 0)
        self._set_meta("empty_context_streak", str(streak + 1))

    def continuity_signals(self) -> dict[str, Any]:
        """Evidence about whether continuity is actually working here.

        Read-only. Returns counts plus any warnings worth showing a human
        in plain words.
        """
        stats = self._stats()
        notes = int(stats.get("hypomnema_active", 0) or 0)
        session = int(self._get_meta("session_counter", "0") or 0)
        streak = int(self._get_meta("empty_context_streak", "0") or 0)

        last_capture = self._get_meta("last_capture_session")
        sessions_since_capture = (
            session - int(last_capture) if last_capture is not None else None
        )

        # A note the fate rule hides (its memory went quiet or faded) is not a
        # missing one: "nothing has been captured" is said only when nothing
        # was, in any state.
        assert self._store is not None
        held = note_counts(self._store, **self._scope_args())

        warnings: list[str] = []
        if notes == 0 and held["hidden"]:
            hidden = (
                "the only one is hidden, because the memory it belongs to"
                if held["hidden"] == 1 else
                f"all {held['hidden']} are hidden, because the memories they belong to"
            )
            warnings.append(
                f"No note reaches the briefing: {hidden} went quiet or faded. A "
                "strong match in recall brings back a quiet one; "
                "include_archived=true reaches a faded one."
            )
        elif notes == 0 and not held["captured"]:
            warnings.append(
                "Nothing has been captured to this scope yet, so every "
                "session starts from zero. If captures are being made, they "
                "are landing somewhere this packet does not read."
            )
        elif notes == 0:
            warnings.append(
                "No note reaches the briefing, though memory was captured to "
                "this scope: every note here was forgotten, replaced or retired."
            )
        if streak >= 3:
            warnings.append(
                f"The last {streak} context packets carried no continuity. "
                "Memory is being read but is coming back empty."
            )

        # The watchdog's rule (mnemos/watchdog.py): a line here is a stall of
        # more than a day with sessions come since, never the ordinary state
        # between sessions. A handoff waiting for the next session, a new
        # store's first day, a week away and a run of short sessions that had
        # nothing to keep are all healthy, and each used to raise ATTENTION,
        # which teaches the reader to ignore it.
        now = datetime.now(timezone.utc)
        moments = continuity_moments(self._store, **self._scope_args())
        last_captured = moments["last_capture"]
        if (
            sessions_since_capture is not None and sessions_since_capture >= 5
            and last_captured is not None and now - last_captured > STALL
        ):
            warnings.append(
                f"No capture has reached this scope in {sessions_since_capture} "
                f"sessions, since {last_captured.date().isoformat()}: either nothing "
                "durable has come up, or captures are landing in another store or "
                "scope. Run: mnemos doctor"
            )
        last_delivery = self._get_meta("last_context_delivery_at")
        first_note = moments["first_live_note"]
        if notes > 0 and last_delivery is None:
            if session >= 2 and first_note is not None and now - first_note > STALL:
                warnings.append(
                    "No starting session has been handed the continuity kept here "
                    f"since {first_note.date().isoformat()}, though {session} sessions "
                    "have used this memory. Run: mnemos hooks install --write"
                )
        elif notes > 0 and last_delivery is not None:
            delivered_at = _moment(last_delivery)
            if delivered_at is None:
                warnings.append(
                    "Continuity exists, but its last delivery time is unreadable."
                )
            elif (
                (now - delivered_at).days >= 7
                and moments["last_write"] is not None
                and moments["last_write"] > delivered_at
            ):
                warnings.append(
                    f"No starting session has been handed continuity in "
                    f"{(now - delivered_at).days} days, though memory has been written "
                    "since. Run: mnemos hooks install --write"
                )
        # A handoff waits for the next session; that is its ordinary state. It
        # has failed only once a session has started since without it: every
        # starting session is handed the newest handoff (see live_handoffs),
        # and a briefing delivered after it was written that did not carry it
        # is that session.
        handoff = self._store.get_latest_handoff(**self._scope_args())
        written = _moment(handoff.get("created_at")) if handoff else None
        delivered = _moment(last_delivery)
        if (
            handoff is not None and int(handoff.get("surface_count") or 0) == 0
            and written is not None and now - written > STALL
            and delivered is not None and delivered > written
        ):
            warnings.append(
                f"A handoff left on {written.date().isoformat()} has not reached any "
                "session, though sessions have started since. Run: mnemos_context"
            )

        return {
            "notes_active": notes,
            "notes_hidden": held["hidden"],
            "session": session,
            "empty_context_streak": streak,
            "sessions_since_capture": sessions_since_capture,
            "last_delivered_at": last_delivery,
            "warnings": warnings,
        }

    def _record_first_capture(self, note_id: str, engram_id: str, content: str) -> None:
        """Record the first capture of a fresh scope for later verification."""

        if self._get_meta("first_capture") is not None or self._get_meta("verified_at") is not None:
            return
        # No excerpt. The wake that says it (``first_restart``) re-reads the
        # note by id, so storing a copy of the text here would put a quotable
        # snapshot of the human's first capture somewhere no deletion path
        # reaches. The harness session tells the first restart apart for a
        # wake that comes through the hook, which has no session count.
        payload = {
            "note_id": note_id,
            "engram_id": engram_id,
            "session": self._current_session(),
            "harness_session": harness_session(),
            "captured_at": datetime.now(timezone.utc).isoformat(),
        }
        self._set_meta("first_capture", json.dumps(payload, ensure_ascii=True, sort_keys=True))

    def author_model(self, signed_as: str = "") -> str:
        """The model signing this write, or ``""`` if unknown.

        Resolved on every write, because the human can switch models in the
        middle of a session: the model the agent signed the write as, the
        operator's MNEMOS_AGENT_MODEL, the name this session last introduced
        itself with, else the model it introduced itself as, then the harness
        transcript. Never a guess. The name comes before the model because it
        outlives it; a write that forgets ``signed_as`` is still the mind's.
        """

        model, name = self.session_identity()
        return signs_here(self._names(), model, name, signed_as=signed_as, models=self._signers)

    def _signers(self) -> set[str]:
        """Everyone who has signed something in this agent's memory."""

        return self._store.signers(self.scope.agent_id) if self._store is not None else set()

    def _no_ones(self, model: str) -> bool:
        """Whether a belief signed so is no one version's here (``is_no_ones``)."""

        return is_no_ones(model, self._names(), self._signers)

    def _not_yours(self, belief: Any, decide: str) -> str:
        """Whose a belief is, to someone who may not ``decide`` about it."""

        whose = called(belief.author_model, self._names())
        if not self._no_ones(belief.author_model):
            return f"This belief is {whose}'s to {decide}, not yours."
        return (f"This belief is signed only {whose}" if whose else "No one signed this belief") + (
            f", so it's no one version's to {decide}.")

    def _not_signed(self, belief: Any, what: str) -> str:
        """To someone who would decide about another's belief, and didn't sign."""

        whose = called(belief.author_model, self._names())
        return ("Nothing was changed: " + (f"this belief is {whose}'s" if whose else "no one signed this belief")
                + f", and your {what} isn't signed. Pass signed_as with your exact model id.")

    def _name_of_ones_own(self, name: str, model: str) -> tuple[str, Settled | None]:
        """Keep ``name`` as what this version of a model goes by, where each
        holds its own beliefs (``authorship.version_names``), and say what became
        of what was signed with it by then, the first time; or keep nothing and
        say why not. It is what the version signs with, and what it signed is
        found by it, so it has to be one version's and no one else's: not
        another's name, nor what a model is called. ``model`` is the version that
        is speaking, ``""`` when nothing says."""
        assert self._store is not None
        signs = clean_model_id(name)
        if not name or signs and signs.lower() == model.lower():
            return "", None
        if not signs:
            return "a name here is what one version signs with, so it has to be one word in plain letters", None
        if not model:
            return "a name here is one version's own, so it takes your exact model id to keep one", None
        settled = None
        with self._store.transaction():
            kept = version_names(self._store.get_meta(version_names_key(self.scope.agent_id), ""))
            giver = next((given for held, given in kept.items() if held.lower() == signs.lower()), "")
            went_by = None
            if not giver:
                known = self._names().get(signs.lower())  # its one mind's, before anyone went by it apart
                went_by = WentBy(self._store, self.scope.agent_id)
                everyones, an_id = went_by.is_everyones(signs, model), reads_as_a_model(signs)
                if an_id and (everyones or not known):
                    return f"{signs} reads as a model's id, and a name here is one version's own", None
                if everyones:
                    return f"{signs} is what every version is called, and a name here is one version's own", None
                giver = known if known and known != model_line(model) else went_by.whose(signs)
            if giver and model_version(giver) != model_version(model):
                whose = line_name(giver) if giver == model_line(giver) else display_name(giver)
                return f"{signs} is {whose}'s name here, and each has its own", None
            if giver != model or went_by:
                settled = (went_by or WentBy(self._store, self.scope.agent_id)).settled(signs, model)
                settle_name(self._store, self.scope.agent_id, signs, settled)
        return "", settled if went_by else None

    def _workdir(self) -> str:
        """The folder this session works in: the one its host named, else this
        process's own."""

        if self._host_workdir is not None:
            return self._host_workdir
        origin = current_origin()
        if origin.get("thread_id") and self._store is not None:
            origin = self._store.entry_origin(**self._scope_args())
        return origin.get("cwd", _working_folder())

    def signs_for_host(self, model: str) -> None:
        """What the host says this session is running signs its writes, as an
        introduction does (the Hermes provider: one process, a runtime for each
        conversation, so nothing in the environment can say). Writes nothing."""

        self._session_author = clean_model_id(model) or self._session_author

    def session_identity(self) -> tuple[str, str]:
        """The model and name this session last introduced itself as, or
        ``""``s.

        Only this session's own introduction counts. One store is shared by
        many sessions and models, and the store-wide declaration once signed
        every session's writes with whichever model introduced itself last
        (a Grok session's, found live on 2026-09-26). With a harness session
        id, the store keeps each session's latest introduction, so every
        process of the session (a restarted server, a CLI capture, `mnemos
        doctor`) reads the same one; without one, only this process's own
        introduction counts. Reading never creates a store.
        """

        if self._store is None and self.db_path.exists():
            self._ensure_init()
        if harness_session() and self._store is not None:
            model, name = session_introduction(self._store.get_meta)
            if model or name or current_origin().get("thread_id"):
                return model, name
        return self._session_author, self._session_name

    def _session_introduction(self) -> str:
        """The model this session last introduced itself as, or ``""``."""

        return self.session_identity()[0]

    def _names(self) -> dict[str, str]:
        """What this memory says about who is who: its given name, and whether
        each version of a model holds its own beliefs (``authorship.memory_names``).
        Never fails, and never opens a store that isn't open."""

        if self._store is None:
            return {}
        return memory_names(self._store.get_meta, self._scope_args())

    def _signer(self) -> Callable[[Any], str]:
        """Who wrote a memory, said to this reader: the writer's name, when it
        was someone else, in a memory where each version holds its own beliefs.
        ``""`` for the reader's own, for one no one signed, for a standing one
        (what the person asked for is every version's, with no name on it), and
        for every memory anywhere else."""

        names = self._names()
        if self._store is None or not each_version(names):
            return lambda engram: ""
        reader = self.author_model()
        standing = {row["id"] for row in self._store.standing_engrams(**self._scope_args())}

        def signer(engram: Any) -> str:
            author = clean_model_id(getattr(engram, "author_model", ""))
            if not author or engram.id in standing or same_self(author, reader, names):
                return ""
            return called(author, names)

        return signer

    def _traced_read(self, *ids: Any) -> None:
        """Note ids the tool call under way showed or returned."""
        if self._trace is not None:
            self._trace["read"].extend(str(i) for i in ids if i)

    def _traced_write(self, *ids: Any) -> None:
        """Note ids the tool call under way wrote."""
        if self._trace is not None:
            self._trace["written"].extend(str(i) for i in ids if i)

    def _traced_author(self, author: str) -> None:
        """The model a write in the tool call under way was signed with."""
        if self._trace is not None and self._trace["author"] is None:
            self._trace["author"] = author

    def _record_trace(self, tool: str, trace: dict[str, Any]) -> None:
        """Write a tool call's memory_trace row, once the call has returned.

        Never fails the call it describes, and never opens a store: a call
        that did not open one leaves no row. Code older than the store writes
        none, since what a row records is newer code's to decide.
        """
        if self._store is None or self._read_only or trace.get("shared"):
            return
        try:
            if self._older_than_store() is not None:
                return
            author = trace["author"]
            if author is None:
                author = self.author_model()
            self._store.record_trace(
                tool=tool,
                agent_id=self.scope.agent_id,
                person_id=self.scope.person_id,
                project_scope=self.scope.project_scope,
                session=harness_session(),
                author_model=author,
                read_ids=trace["read"],
                written_ids=trace["written"],
            )
            # A tool call is the agent living, and the day counts on its own
            # clock (see consolidation/lived.py). Maintenance is not, and
            # neither is a message arriving (the cue).
            if self._marks_lived and tool not in ("maintain", "cue"):
                self._store.mark_lived(self.scope.agent_id)
        except Exception:
            pass

    @contextmanager
    def _after_saving(self, saved: str) -> Iterator[list[str]]:
        """Run what a write does once what it saved has committed: its
        bookkeeping (meta, the vector, recall's meaning index, maintenance),
        which never fails the call.

        A capture whose memory was saved raised "database is locked" when the
        meta write after it met another process's lock, and an agent told its
        capture failed captures again: one thing remembered twice. Now the
        first failure here stops the rest, is logged once, and the call
        answers with what it saved, as usual. The failed write's transaction
        is rolled back, so the store is as the next write needs it. What went
        wrong is yielded, one line or none, for a result that reports on its
        bookkeeping (a capture's maintenance). ``saved`` names what was saved,
        for the log.

        Inside a host mutation or a caller's transaction nothing has committed
        yet: there a failure fails the call, and the whole operation rolls
        back with it.
        """
        failed: list[str] = []
        if self._host_mutation_active or getattr(self._store, "_transaction_depth", 0):
            yield failed
            return
        try:
            yield failed
        except Exception as exc:
            failed.append(f"{type(exc).__name__}: {exc}")
            logging.getLogger(__name__).warning(
                "Saved %s; what follows the save stopped: %s", saved, failed[0],
            )
            if self._store is not None:
                try:
                    self._store._rollback()
                except sqlite3.Error:
                    pass

    def _maintain_after_saving(self, saved: str) -> str:
        """A write's automatic maintenance, after its save: bookkeeping, which
        never fails the call (``_after_saving``)."""
        with self._after_saving(saved) as failed:
            return self.maintain(auto=True)
        return _maintenance_stopped(failed[0])

    def _signed_line(self, author: str, signed_as: str = "") -> str:
        """How a write was signed, for its reply. Where each version of a model
        holds its own beliefs, what the agent signed it with may have given way
        (``authorship.signs_here``), and it is told how to have a name here."""

        asked = clean_model_id(signed_as)
        if author and asked and asked.lower() != author.lower():
            return (
                f"Signed: {signature(author)}, not {asked}. Here a name signs once you've "
                "introduced yourself with it (mnemos_introduce)."
            )
        if author:
            return f"Signed: {signature(author)}"
        return (
            "Unsigned: Mnemos couldn't tell which model you are. Call "
            "mnemos_introduce with your exact model id so your notes carry "
            "your name."
        )

    @_notice_when_older
    @_traced("introduce")
    def introduce(self, agent_model: str, agent_name: str = "") -> str:
        """Record the agent's self-declared model so maintenance stays kin.

        The declaration also signs what this session writes, when a write
        doesn't carry its own ``signed_as``: with the name, when one is given,
        else the model (``author_model``). The model is kept either way, in
        the session's record and the store's ``agent_model``, since the name
        doesn't say which model runs. It is this session's alone: kept
        under the harness session's id when there is one (and in this process
        either way), never as a signature for other sessions.
        """

        model = (agent_model or "").strip()
        if not model:
            return (
                "Introduction needs agent_model: your own model id "
                "(for example claude-opus-5-5), exactly as your system prompt gives it."
            )

        # The page names the mind, and tells its own memories from a
        # colleague's, by this. When the operator's MNEMOS_AGENT_MODEL signs
        # every write, it is the operator's, not this declaration.
        env_model = named_in_the_environment("MNEMOS_AGENT_MODEL").strip()
        signs = clean_model_id(env_model) or model
        self._set_meta("agent_model", signs)
        name = " ".join(agent_name.split())
        apart = each_version(self._names())
        said, not_kept, settled = clean_model_id(model), "", None
        if apart:
            # Which version is speaking is what the harness says, where the
            # model only said it is Claude, or Opus.
            version = said if said and not says_no_version(said, models=self._signers) else detect_harness_model()
            not_kept, settled = self._name_of_ones_own(name, version)
            said = version or said
        if not_kept:
            name = ""
        session = harness_session()
        if not current_origin().get("thread_id"):
            self._session_author = said
            self._session_name = name
        if session:
            # Written even when the id doesn't look like a model's, so an
            # earlier introduction of this session stops signing its writes.
            assert self._store is not None
            key = session_introduction_key(session)
            self._store.set_meta(key, session_introduction_record(said, name, self._store.get_meta(key)))
        # An id Mnemos can't parse still names its giver, so two unknown models
        # never share a name.
        giver = model_line(signs) or signs.strip().lower()
        stored = self._get_meta("agent_name_model", "") or ""
        if apart:
            pass  # the memory isn't one mind's to name: each version has its own
        elif name:
            self._set_meta("agent_name", name)
            self._set_meta("agent_name_model", giver)
        elif (model_line(stored) or stored.strip().lower()) != giver:
            # A name is its line's: another line introducing itself without
            # one doesn't inherit it; the live store went on calling Opus
            # "Grok" after Grok had introduced itself once.
            self._set_meta("agent_name", "")
            self._set_meta("agent_name_model", "")

        # Keep this runtime and any outer host transaction alive. Reopening the
        # store here used to split introduction into multiple transactions.
        self._agent_model_hint = model
        try:
            from .llm import create_client

            self._llm_client = (
                create_client(agent_model_hint=model)
                if self._use_dedicated_model and _dedicated_model_requested()
                else None
            )
        except Exception:
            self._llm_client = None
        if self._encoder is not None:
            self._encoder._llm_client = self._llm_client

        lines = [
            "Introduction recorded.",
            f"Agent model: {model}",
            f"Agent name: {name or (f'(none kept: {not_kept})' if not_kept else '(none given)')}",
            "Your memory is maintained by you — Mnemos never calls another "
            "model to do it.",
        ]
        if env_model:
            lines.append(
                f"Note: MNEMOS_AGENT_MODEL={env_model} is set in the environment "
                "and takes precedence over this declaration."
            )
        signer = self.author_model()
        if signer:
            lines.append(f"Notes you write in this session are signed {signature(signer)}.")
        else:
            lines.append(
                f"{model!r} doesn't say which version you are, so your notes stay unsigned. Your exact model id does."
                if apart and clean_model_id(model) else
                f"{model!r} doesn't look like a model id, so your notes stay unsigned."
            )
        if settled is not None and settled.unsaid:
            lines.append(
                f"Signed {name} here already: {settled.unsaid:,}. Nothing says by which version, and no other "
                "is known to have gone by it then, so that reads as yours."
            )
        if settled is not None and settled.no_ones:
            lines.append(
                f"Signed {name} here, maybe by another version: {len(settled.no_ones):,}. That is signed "
                f"{settled.line or 'by no one'} now, and is no one version's."
            )
        if name and not clean_model_id(name):
            # The name is kept as the mind's name, but a signature is one
            # word, so it can't sign; say so rather than promise it does.
            lines.append(
                f"{name!r} is kept as your name, but a signature is one word, so it "
                "can't sign your notes; to sign with your name, introduce yourself "
                "with a one-word form of it."
            )
        return "\n".join(lines)

    @_notice_when_older
    @_traced("context")
    def context(self, query: str = "", max_results: int = 5) -> str:
        """Return the session-start briefing, the one the hook injects.

        The shared packet comes first. After it, only what belongs to this
        call: the first-session ritual while onboarding lasts, and, when
        ``query`` is given, what else in memory matches it (at most
        ``max_results`` of each kind), in the room left under the packet's
        budget. The first restart is the packet's own (``first_restart``).
        Building the packet runs no maintenance; that rides on captures,
        corrections and mnemos_maintain.

        What the packet showed counts as shown in this session, exactly as the
        session-start hook's briefing does (``_record_briefing_shown``), so
        the prompt hook's cue doesn't bring those lines again.
        """

        self._ensure_init()
        assert self._store is not None

        # Onboarding reads the store exactly as the session found it.
        status = self._onboarding_status()
        self._current_session()
        words_only = self._words_only_wake_line()
        packet = self._briefing_packet(session_counter=self._current_session(), footer=words_only)
        light = packet["wake"] == "light"
        if light:
            # A light wake (MNEMOS_WAKE=light: a Codex dream's server) spends
            # nothing a session would: what it showed is traced as read, and
            # the deliveries stay for the next session with someone in it.
            self._traced_read(*sorted(shown_ids(packet)))
        else:
            self._record_briefing_shown(packet)
            shown = packet.get("shown") or {}
            asked = set(shown.get("questions") or [])
            self._traced_read(
                *sorted(shown_ids(packet)),
                *(item["target_id"] for item in packet.get("reflections") or [] if item["id"] in asked),
            )

        parts = [packet["prompt"]] if packet["prompt"] else []
        if not light:
            block = self._onboarding_block(status) or self._existing_agent_part(status)
            if block:
                parts.append(block)
        if query.strip():
            # The handoff shown whole takes no room from the rest.
            room = room_after("\n\n".join(parts), PACKET_MAX_CHARS + handoff_room(packet))
            section = self._query_results(query, max_results, shown_ids(packet), room)
            if section:
                parts.append(section)
        if light:
            return "\n\n".join(parts)
        if not parts:
            # The wake is the agent's own words; memories kept without them are
            # still here, and saying nothing carried over would be untrue.
            kept = int(self._stats().get("engrams_active", 0) or 0)
            if kept:
                count = "1 memory is" if kept == 1 else f"{kept} memories are"
                parts.append(
                    f"Nothing to wake with yet in my own words, but {count} kept: "
                    "recall finds them when something needs them."
                )
                if words_only:
                    parts.append(words_only)
                # Recall reaches them, so this isn't the silent amnesia the
                # empty-packet streak exists to catch: it is left as it is.
                return "\n\n".join(parts)
            else:
                parts.append(
                    "Nothing has carried over yet: no handoff, notes or beliefs in this "
                    "memory. Capture durable context as the conversation gives it."
                )
        self._note_context_outcome(carried_count(packet))
        return "\n\n".join(parts)

    def _record_briefing_shown(self, packet: Mapping[str, Any]) -> None:
        """Record what a briefing showed for the Claude Code session this
        process serves, as the session-start hook records its own (``mnemos
        hook session-start``): the ids it named, the memory each shown note is
        one object with, and the words shown. Only a briefing that says
        something, and only in a harness session. The record is a small file
        outside the store (``cue.record_briefing``, which never raises).

        Without it, a session that fetched its briefing through mnemos_context
        (no session-start hook) had those same lines offered again by the
        prompt hook's cue."""
        session = harness_session()
        if not session or not (packet.get("prompt") or "").strip():
            return
        from .cue import record_briefing

        ids, texts = shown_memories(dict(packet))
        record_briefing(session, db_path=str(self.db_path), **self._scope_args(), ids=ids, texts=texts)

    def _note_session(self) -> str:
        """Whose handoff counts as this one's own: the conversation this
        runtime was told it serves, else the harness session.

        Only handoffs go by it. A conversation can outlive many sessions, and
        what counts once per session (a recall's reinforcement, among others)
        must not become once per conversation, or a long-lived Telegram topic
        would stop strengthening what it uses.
        """
        return self.conversation or harness_session()

    def glance(self) -> str:
        """Where things stand, read without waking: who the agent is with, how
        they work and where it left off (a light wake), and nothing recorded.
        No session is counted, no showing spent, no day marked as lived, and it
        carries no question, note or reply, which ask for an answer.

        For a run nobody is in (a host's scheduled job), which reads a memory
        and leaves it as it found it. ``""`` when the memory has nothing to say.
        """
        self._ensure_init()
        assert self._store is not None
        packet = build_context_packet(
            self._store,
            "",
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
            include_engrams=False,
            include_reflections=False,
            mark_surfaced=False,
            wake="light",
            reader_model=self.author_model(),
            reader_session=self._note_session(),
            workdir=self._workdir(),
            older_than_store=self._older_than_store() is not None,
            person_name=named_in_the_environment("MNEMOS_PERSON_NAME"),
        )
        return (packet.get("prompt") or "").strip()

    def _briefing_packet(
        self,
        *,
        workdir: str | None = None,
        reader_model: str | None = None,
        reader_session: str | None = None,
        session_counter: int | None = None,
        footer: str = "",
    ) -> dict[str, Any]:
        """The shared packet, built as the session-start hook builds it.

        Each input defaults to what this process can see: the model making the
        call, the session whose handoff is its own (``_note_session``) and the
        working folder (``_workdir``). Claude Code starts each session's server
        in the session's own folder, so the folder ranks notes the way the
        hook's payload does; it never chooses the scope.
        """
        assert self._store is not None
        origin = self._store.entry_origin(**self._scope_args())
        return build_context_packet(
            self._store,
            "",
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
            include_engrams=False,
            reader_model=self.author_model() if reader_model is None else reader_model,
            reader_session=self._note_session() if reader_session is None else reader_session,
            session_counter=session_counter,
            workdir=self._workdir() if workdir is None else workdir,
            older_than_store=self._older_than_store() is not None,
            person_name=named_in_the_environment("MNEMOS_PERSON_NAME"),
            footer=footer,
            wake=named_in_the_environment("MNEMOS_WAKE") or "full",
            reader_project_id=origin.get("project_id", ""),
        )

    def _meaning_off(self) -> str:
        """Why recall matches words only in this process, or ``""``
        (``embedding_index.meaning_off``, told what this runtime's index found)."""
        from .store import embedding_index

        return embedding_index.meaning_off(self._embedding_index)

    def _words_only_wake_line(self) -> str:
        """The wake's line while recall matches words only, or ``""``."""
        return words_only_wake_line(self._meaning_off())

    def _query_results(self, query: str, max_results: int, shown: set[str], room: int) -> str:
        """What else matches ``query``, after the packet: notes, then durable
        memories, as recall finds them, leaving out everything the packet
        showed. Whole entries only, in ``room`` characters; ``""`` when none
        fits. Only the memories kept are reinforced."""
        assert self._store is not None
        continuity = self._store.search_hypomnema(
            query,
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
            limit=max_results + len(shown),
            exclude_kinds=("handoff", "maintenance_report"),
        )
        continuity = [
            entry for entry in _filter_continuity(query, continuity)
            if entry["id"] not in shown
            and DREAM_JOURNAL_TAG not in (entry.get("tags") or [])
        ][:max_results]
        memories = self._retrieve(query, max_results=max_results, exclude=shown)

        heading = f'### For "{query.strip()}"'
        if not continuity and not memories:
            said = f"{heading}\nNothing else in memory matches this."
            return said if len(said) <= room else ""
        signer = self._signer()
        section, kept = fit_section(
            heading,
            [
                ("Continuity notes:", [(("note", entry["id"]), _format_continuity(entry, query)) for entry in continuity]),
                ("Relevant memories:", [(("memory", index), _format_memory(result, query, signer(result.engram)))
                                        for index, result in enumerate(memories)]),
            ],
            room,
        )
        self._traced_read(*(
            key if kind == "note" else memories[key].engram.id for kind, key in kept
        ))
        self._reinforce_returned(
            query, [memories[index] for kind, index in kept if kind == "memory"],
        )
        return section

    @_notice_when_older
    @_traced("handoff")
    def handoff(self, text: str, signed_as: str = "") -> str:
        """Save the agent's exact private note for the next session, signed
        with ``signed_as`` when the agent gives its model id."""

        if not text.strip():
            return "Nothing saved: handoff text was empty."
        self._ensure_init()
        assert self._store is not None
        author = self.author_model(signed_as)
        self._traced_author(author)
        session = self._note_session()
        handoff_id = self._store.write_handoff(
            text,
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
            author_id=self.scope.agent_id,
            author_model=author,
            author_session=session,
            # Claude Code starts each session's server in the session's folder.
            author_place=place_of(self._workdir()),
            # Code older than the store replaces only this session's own note.
            # Retiring other sessions' notes by count is a rule; they stay
            # active until current code retires them.
            retire_crowded=self._older_than_store() is None,
        )
        self._traced_write(handoff_id)
        # Recall finds it by its meaning from the next call on, once it has
        # passages; by its words it is found at once. Bookkeeping, after the
        # save: it never fails the call (_after_saving).
        with self._after_saving(f"handoff {handoff_id}"):
            self._index_for_recall(budget=None, only={handoff_id})
        if session:
            lasts = (
                "It replaces only the handoff this session left before; notes "
                "other sessions left stay beside it. It remains active until "
                "this session replaces it or you forget it."
            )
        else:
            lasts = (
                "It will be delivered first in the next session and will remain "
                "active until you replace or forget it."
            )
        return (
            "Session handoff saved exactly as written.\n"
            f"Handoff ID: {handoff_id}\n"
            f"{self._signed_line(author, signed_as)}\n"
            f"{lasts}"
        )

    @_notice_when_older
    @_traced("journal")
    def journal(self, text: str = "", signed_as: str = "", mood: str = "", day: str = "") -> str:
        """Write in the agent's own journal, or, with no text, read it back.

        The journal is the agent's: this call is the only path that writes it,
        and what it writes is the agent's own words, stored exactly as
        supplied. Each entry records who signed it (``signed_as``, resolved as
        a handoff's is), whether it was written in a conversation or alone in
        a quiet hour between sessions (``MNEMOS_HOUR_ID``, which only the
        hour's runner sets, says which, and the hour), the harness session and
        the time. ``mood`` is optional and the agent's: nothing computes one.

        An entry is not a memory. No pass summarizes, rewrites, decays,
        softens, promotes or expires it, and none reads it to decide anything.
        Recall finds it by its words and its meaning, marked as journal, and
        the waking packet carries the first line of the latest one while it is
        under three days old.

        With no text it reads instead: the last ``JOURNAL_READ`` entries,
        newest first, each with its date and how it was written; with ``day``
        (``YYYY-MM-DD``), every entry of that day instead, the day as this
        machine's clock has it, which is how the person's page groups them.
        Reading never creates a store.
        """

        day = (day or "").strip()
        if day:
            try:
                wanted = datetime.strptime(day, "%Y-%m-%d").date()
            except ValueError:
                return f"day must be a date written YYYY-MM-DD (for example 2026-11-23), not {day!r}."
            if text.strip():
                return "day is for reading: leave text empty to read that day's entries, or leave day out to write."
            return self._read_journal(signed_as, on=wanted)
        if not text.strip():
            return self._read_journal(signed_as)
        self._ensure_init()
        assert self._store is not None
        author = self.author_model(signed_as)
        self._traced_author(author)
        hour = current_hour()
        entry_id = self._store.write_journal_entry(
            text,
            **self._scope_args(),
            mood=mood,
            written="between_sessions" if hour else "in_conversation",
            session_id=harness_session(),
            model_id=author,
            hour_id=hour,
        )
        self._traced_write(entry_id)
        # Recall finds it by its words at once, and by its meaning from the
        # next call on, as it does a handoff; that never fails the call.
        with self._after_saving(f"journal entry {entry_id}"):
            self._index_for_recall(budget=None, only={entry_id})
        return (
            "Journal entry kept exactly as written.\n"
            f"Journal ID: {entry_id}\n"
            f"{self._signed_line(author, signed_as)}"
        )

    def _read_journal(self, signed_as: str = "", last: int = JOURNAL_READ, on: Any = None) -> str:
        """The newest journal entries, newest first, each whole, with its date
        and how it was written; never creates a store. With ``on`` (a date),
        every entry written that day by this machine's clock instead. Whose
        each is depends on who reads (``signed_as`` says, as it does for a
        write): one a colleague wrote, or no one can place, says so, and the
        line about a colleague's words follows once."""
        nothing = f"Your journal has no entries on {on.isoformat()}." if on else "Your journal is empty."
        if self._store is None and not self.db_path.exists():
            return nothing
        self._ensure_init()
        assert self._store is not None
        if on is None:
            entries = self._store.journal_entries(**self._scope_args(), limit=last)
        else:
            entries = [entry for entry in self._store.journal_entries(**self._scope_args())
                       if _local_day(entry["created_at"]) == on]
        if not entries:
            return nothing
        self._traced_read(*(entry["id"] for entry in entries))
        reader, session = self.author_model(signed_as), harness_session()
        count = f"{len(entries)} {'entry' if len(entries) == 1 else 'entries'}"
        lines = [
            f"Your journal on {on.isoformat()} (this machine's day), {count}, newest first:" if on
            else f"Your journal, the last {count}, newest first:"
        ]
        not_yours = False
        for entry in entries:
            label, whose = whose_handoff(_signed_row(entry), reader, session, self._names())
            not_yours = not_yours or whose not in ("own", KIN)
            lines += [
                "",
                f"{_local_time(entry['created_at']) if on else entry['created_at'][:16].replace('T', ' ') + ' UTC'}, "
                f"{entry['written']}: {label}",
            ]
            if entry["mood"]:
                lines.append(f"Mood: {entry['mood']}")
            lines.append(entry["text"])
        if not_yours:
            lines += ["", COLLEAGUE_LINE]
        return "\n".join(lines)

    @_notice_when_older
    @_traced("note")
    def note(
        self, text: str, kind: str, signed_as: str = "", in_reply_to: str = "",
    ) -> str:
        """Leave the person a note, in the agent's own words, for them to read
        when they choose.

        ``kind`` says what it is (``NOTE_KINDS``: made, noticed, worried,
        disagree, question or pickup); anything else is refused, with the
        list. ``in_reply_to`` names a note of this scope the note answers,
        such as a reply of theirs. Stored exactly as supplied and signed as a
        handoff is, with the hour when written in one. Nothing is sent: the
        note waits where the person reads it, and their reply comes back in
        what the agent wakes with.
        """

        if not text.strip():
            return "Nothing saved: the note was empty."
        kind = (kind or "").strip().lower()
        problem = note_kind_problem(kind)
        if problem:
            return f"Nothing saved: {problem}"
        self._ensure_init()
        assert self._store is not None
        author = self.author_model(signed_as)
        self._traced_author(author)
        try:
            note_id = self._store.write_note(
                text,
                author="agent",
                **self._scope_args(),
                kind=kind,
                model_id=author,
                in_reply_to=in_reply_to,
                session_id=harness_session(),
                hour_id=current_hour(),
            )
        except ValueError as exc:
            return f"Nothing saved: {exc}"
        self._traced_write(note_id)
        return (
            "Note kept exactly as written.\n"
            f"Note ID: {note_id}\n"
            f"Kind: {kind}\n"
            f"{self._signed_line(author, signed_as)}\n"
            "It waits for them to read; nothing was sent or announced."
        )

    def reply_to_note(self, note_id: str, text: str) -> str:
        """Keep the person's own reply to one of the agent's notes, and return
        its id. Raises ``ValueError`` with a plain reason when it is refused.

        This stores the person's words, signed as the person's (``author``
        'person', no model), and the person's own command is its one caller
        (``mnemos notes reply``): no tool the agent calls reaches it. It is
        refused inside one of the agent's quiet hours, where no one is in the
        room to write it. The reply reaches the agent's next waking packet
        once.
        """

        if not (note_id or "").strip():
            # The store keeps a note of the person's own with no note named;
            # a reply with none named must not become one.
            raise ValueError("A reply answers one of the agent's notes.")
        return self._person_writes(text, "reply", in_reply_to=note_id)

    def person_note(self, text: str) -> str:
        """Keep a note of the person's own to the agent, one that answers
        nothing, and return its id. Raises ``ValueError`` with a plain reason
        when it is refused.

        Like a reply, this stores the person's words exactly as given, signed
        as the person's (``author`` 'person', no kind, no model), and only the
        person's own surfaces call it (``mnemos notes write`` and the
        interface's ``note``): no tool the agent calls reaches it, and
        ``mnemos_note`` stays the agent's. It is refused inside one of the
        agent's quiet hours, and past ``MAX_REPLY_CHARS``. It reaches the
        agent's next waking packet once, through the replies' path, as their
        own note.
        """

        return self._person_writes(text, "note")

    def _person_writes(self, text: str, what: str, *, in_reply_to: str = "") -> str:
        """Store the person's own words as a ``what`` ("reply" or "note"),
        under the rules both share."""
        if current_hour():
            raise ValueError(
                f"A {what} is the person's own words, and no one is in the room during "
                "one of the agent's hours."
            )
        if len(text) > MAX_REPLY_CHARS:
            raise ValueError(
                f"A {what} is at most {MAX_REPLY_CHARS:,} characters; this one is {len(text):,}."
            )
        self._ensure_init()
        assert self._store is not None
        return self._store.write_note(
            text,
            author="person",
            **self._scope_args(),
            in_reply_to=in_reply_to,
            session_id=harness_session(),
        )

    def journal_entries(self, last: int = JOURNAL_READ) -> list[dict[str, Any]]:
        """The newest ``last`` journal entries of this scope, newest first, in
        the shape the command and the interface read (``journal_entry_view``).
        Reads, and never creates a store."""
        if self._store is None and not self.db_path.exists():
            return []
        self._ensure_init()
        assert self._store is not None
        return journal_view(self._store, last=last, **self._scope_args())

    def notes(self, unread: bool = False) -> list[dict[str, Any]]:
        """The notes of this scope, both authors', newest first, in the shape
        the command and the interface read (``note_view``). With ``unread``,
        only the agent's notes the person has not read. Reads, and never
        creates a store."""
        if self._store is None and not self.db_path.exists():
            return []
        self._ensure_init()
        assert self._store is not None
        return notes_view(self._store, unread=unread, **self._scope_args())

    def mark_notes_read(self, note_ids: Collection[str]) -> list[str]:
        """Record that the person read these notes of the agent's. Bookkeeping,
        so code older than the store leaves it alone."""
        self._ensure_init()
        assert self._store is not None
        if self._older_than_store() is not None:
            return []
        return self._store.mark_notes_read(note_ids, **self._scope_args())

    def _recall_by_id(self, note_id: str) -> str:
        """A note the packet showed, read whole by its id, or ``""``.

        The packet cuts long notes and gives each cut one its id. A handoff
        comes back framed as the packet framed it, active or not. A continuity
        note comes back only while it is live: one that was forgotten stays
        forgotten. So does a durable memory that was forgotten or replaced by
        a correction. A durable memory read this way is reinforced as a recall
        would reinforce it: a dormant one wakes, and one that faded into the
        archive is brought back first (``resharpen``). Its id is the one way
        to reach a faded memory without asking recall to search the archive.

        A note and its memory are one capture, and a note shares its memory's
        fate, so the note's id reaches the memory too: a note whose memory has
        gone quiet or faded brings it back exactly as the memory's id would.
        The id of a note or memory a correction replaced says so and names
        the version now in use, and never shows the words it replaced.
        """
        assert self._store is not None
        scope = {
            "agent_id": self.scope.agent_id,
            "person_id": self.scope.person_id,
            "project_scope": self.scope.project_scope,
        }
        if _ENTRY_ID.fullmatch(note_id):
            note = self._store.get_hypomnema_entry(note_id, **scope)
            if not note:
                return self._recall_journal_or_note(note_id)
            if note.get("entry_kind") == "handoff":
                label, whose = whose_handoff(
                    note, self.author_model(), self._note_session(), self._names())
                lines = [f"{label}:", note["content"]]
                if whose not in ("own", KIN):
                    lines.append(COLLEAGUE_LINE)
                if not note.get("active"):
                    lines.append(
                        "This note is no longer active: a newer one replaced it or it was forgotten."
                    )
                return "\n".join(lines)
            if not note.get("active"):
                return self._replaced_by(note_id, "Note")
            brought = self._bring_back_memory_of(note)
            if brought is None:
                return self._replaced_by(note_id, "Note")
            lines = [
                f"Note {note_id}, {note_signature(note)}, {_age_text(note['created_at'])}{origin_suffix(note)}:",
                note["content"],
            ]
            return "\n".join(lines + ([brought] if brought else []))
        if _ENGRAM_ID.fullmatch(note_id):
            engram = self._store.get_engram_in_scope(note_id, **scope)
            if engram is None:
                return ""
            faded = engram.state == "archived"
            if faded:
                # Only decay's door opens back. What the agent forgot, or
                # replaced with a correction, it closed on purpose; a
                # replaced one names what replaced it.
                engram = self._restore_faded(engram)
                if engram is None:
                    return self._replaced_by(note_id, "Memory")
            quiet = engram.state == "dormant"
            kind = "Lesson" if {"lesson", "distilled"} & set(engram.tags or []) else "Memory"
            by = self._signer()(engram)
            lines = [f"{kind} {note_id}, {_age_text(engram.created_at)}{f', by {by}' if by else ''}"
                     f"{origin_suffix({'origin': engram.origin})}:", engram.content]
            if engram.impact and engram.impact != engram.content:
                if self._store.meaning_kept_from_before(engram.impact, engram.lineage.supersedes):
                    lines.append(
                        f"What it changed, from before this correction (it may no longer hold): {engram.impact}"
                    )
                else:
                    lines.append(f"What it changed: {engram.impact}")
            if faded:
                lines.append(
                    "It had faded into the archive; recalling it by its id brought it back."
                    if engram.state == "active"
                    else "It has faded into the archive, and this session's code leaves it there."
                )
            elif quiet:
                lines.append("It had gone quiet.")
            # A correction remembers what it replaced, by id: the words stay
            # with the memory it replaced, out of recall.
            if engram.lineage.supersedes:
                lines.append(
                    f"It replaced {_id_list('memory', engram.lineage.supersedes)} "
                    "through a correction."
                )
            # Asking for a memory by its id is a use, as a query that returns
            # it is: reinforced the same way, once a session and never by
            # code older than the store, and a dormant one wakes as it would
            # from a query. A note has no reinforcement.
            if engram.state in ("active", "dormant"):
                self._reinforce_returned(
                    note_id, [RetrievalResult(engram=engram, score=1.0, retrieval_path="id")],
                )
            return "\n".join(lines)
        return ""

    def _recall_journal_or_note(self, entry_id: str) -> str:
        """A journal entry or a note of this scope, read whole by its id, or
        ``""``. Neither is a memory, so reading one reinforces and wakes
        nothing. One a colleague wrote says so, as a handoff does."""
        assert self._store is not None
        scope = self._scope_args()
        reader, session = self.author_model(), harness_session()
        entry = self._store.get_journal_entry(entry_id, **scope)
        if entry is not None:
            label, whose = whose_handoff(_signed_row(entry), reader, session, self._names())
            lines = [f"Journal entry ({entry['written']}), {label}:", entry["text"]]
            if entry["mood"]:
                lines.append(f"Mood: {entry['mood']}")
            if whose not in ("own", KIN):
                lines.append(COLLEAGUE_LINE)
            return "\n".join(lines)
        note = self._store.get_note(entry_id, **scope)
        if note is None:
            return ""
        if note["author"] == "person":
            lines = [f"The person's reply, {_age_text(note['created_at'])}:", note["text"]]
            if note["in_reply_to"]:
                lines.append(f"It answers note {note['in_reply_to']}.")
            return "\n".join(lines)
        label, whose = whose_handoff(_signed_row(note), reader, session, self._names())
        lines = [f"Note to the person ({note['kind']}), {label}:", note["text"]]
        if whose not in ("own", KIN):
            lines.append(COLLEAGUE_LINE)
        return "\n".join(lines)

    def _bring_back_memory_of(self, note: dict[str, Any]) -> str | None:
        """Read a note's memory as its id would be read, since the note shares
        its fate: one that went quiet wakes, and one that faded into the
        archive is restored, by the rules recall by the memory's id follows
        (never by code older than the store). Returns the line saying what
        happened, ``""`` when the memory is in use or the note has none of
        its own (a memory it only references is not its fate), and None when
        it was forgotten or replaced, which leaves the note out of use with
        it."""
        assert self._store is not None
        scope = self._scope_args()
        memory_id = self._store.pair_memory_id(note)
        engram = self._store.get_engram_in_scope(memory_id, **scope) if memory_id else None
        if engram is None or engram.state not in ("dormant", "archived"):
            return ""
        faded = engram.state == "archived"
        if faded:
            engram = self._restore_faded(engram)
            if engram is None:
                return None
        if engram.state in ("active", "dormant"):
            self._reinforce_returned(
                note["id"], [RetrievalResult(engram=engram, score=1.0, retrieval_path="id")],
            )
        back = self._store.engram_state_in_scope(engram.id, **scope) == "active"
        older = self._older_than_store() is not None
        if faded:
            if back:
                return "Its memory had faded into the archive; recalling the note brought it back."
            return "Its memory has faded into the archive, and this session's code leaves it there."
        if back:
            return "Its memory had gone quiet; recalling the note woke it."
        if older:
            return "Its memory has gone quiet, and this session's code leaves it there."
        return "Its memory has gone quiet."

    def _replaced_by(self, pair_id: str, label: str) -> str:
        """What reading a replaced note or memory by its id says: that a
        correction replaced it, and the id of its version now in use. Never
        its words: what a correction replaced stays out of recall, kept as a
        trace. ``""`` for one that was forgotten, and for one whose line of
        corrections ends in something forgotten."""
        assert self._store is not None
        current = self._latest(pair_id)
        if current == pair_id:
            return ""
        note, engram = self._store.capture_pair(current, **self._scope_args())
        if label == "Note":
            live = note is not None and bool(note.get("active"))
        else:
            live = engram is not None and engram.state != "archived"
        if not live:
            return ""
        return (
            f"{label} {pair_id} was replaced by a correction. Its current version "
            f"is {label.lower()} {current}; recall that id to read it."
        )

    def _restore_faded(self, engram: Engram) -> Engram | None:
        """Return only a memory that still qualifies for recovery.

        A forget or correction can change the reason while the memory stays
        archived. Check it under the same write lock that restores the row.
        Read-only, or run by code older than the store, this restores nothing
        and so waits for no lock: the memory is read as it lies.
        """
        assert self._store is not None
        stays = self._read_only or self._older_than_store() is not None
        with nullcontext() if stays else self._store.transaction():
            current = self._store.get_engram_in_scope(engram.id, **self._scope_args())
            if current is None or current.lineage.superseded_by:
                return None
            if current.state != "archived":
                return current  # Another recall already brought it back.
            if self._store.archive_reason(current.id) not in RECALLABLE_ARCHIVE_REASONS:
                return None
            if stays or self._older_than_store() is not None:
                return current
            restored = resharpen(self._store, current.id)
            if restored is not None:
                self._traced_write(restored.id)
            return restored

    def _faded_matches(self, query: str, max_results: int) -> list[Engram]:
        """The memories that faded into the archive and that ``query`` names,
        the closest first, then the newest: at least half of its meaningful
        words, and two when it has two or more (the bar a correction's query
        must clear). Every faded memory in the scope is weighed, page by page,
        and only the closest are kept in hand. A memory forgotten or replaced
        by a correction is never among them."""
        assert self._store is not None
        if not _named_terms(query) - _CORRECTION_VERBS:
            return []

        def named() -> Any:
            position = 0
            before: str | None = None
            while True:
                page = self._store.faded_engrams(
                    agent_id=self.scope.agent_id,
                    person_id=self.scope.person_id,
                    project_scope=self.scope.project_scope,
                    before_id=before,
                )
                if not page:
                    return
                for engram in page:
                    shared = _named_by(query, " ".join([
                        engram.content or "", engram.content_at_encoding or "", engram.impact or "",
                    ]))
                    if shared:
                        yield shared, position, engram
                    position += 1
                before = page[-1].id

        closest = heapq.nsmallest(max(1, max_results), named(), key=lambda m: (-m[0], m[1]))
        return [engram for _shared, _position, engram in closest]

    def identity_graph(self, max_nodes: int = 18) -> dict[str, Any]:
        """Build a portable identity graph snapshot for visual-capable clients."""

        self._ensure_init()
        assert self._store is not None

        max_nodes = min(max(int(max_nodes or 18), 4), 48)
        stats = self._stats()
        continuity = self._store.search_hypomnema(
            "",
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
            limit=max_nodes,
        )
        continuity = [
            entry for entry in continuity
            if entry.get("entry_kind") == "continuity"
        ]
        # Who the agent is, drawn from what it wrote.
        engrams = self._store.get_active_engrams(
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
            limit=max_nodes,
            load_connections=False,
            author_kind="agent",
        )

        domain_counts: dict[str, int] = {}
        for entry in continuity:
            domain = entry.get("domain") or "topical"
            domain_counts[domain] = domain_counts.get(domain, 0) + 1

        nodes: list[dict[str, Any]] = [
            {
                "id": f"agent:{self.scope.agent_id}",
                "label": self.scope.agent_id,
                "kind": "agent",
                "weight": 1.0,
            }
        ]
        edges: list[dict[str, Any]] = []
        for domain, count in sorted(domain_counts.items(), key=lambda item: (-item[1], item[0])):
            domain_id = f"domain:{domain}"
            nodes.append({
                "id": domain_id,
                "label": domain,
                "kind": "domain",
                "weight": count,
            })
            edges.append({
                "source": f"agent:{self.scope.agent_id}",
                "target": domain_id,
                "relation": "contains",
                "strength": min(1.0, 0.35 + count * 0.12),
            })

        for entry in continuity[:max_nodes]:
            domain = entry.get("domain") or "topical"
            node_id = f"continuity:{entry['id']}"
            nodes.append({
                "id": node_id,
                "label": short_label(entry.get("content", ""), 44),
                "kind": "continuity",
                "domain": domain,
                "confidence": round(float(entry.get("confidence", 0.0)), 3),
                "salience": round(float(entry.get("salience", 0.0)), 3),
                "created_at": entry.get("created_at"),
            })
            edges.append({
                "source": f"domain:{domain}",
                "target": node_id,
                "relation": "anchors",
                "strength": round(float(entry.get("salience", 0.5)), 3),
            })

        for engram in engrams[: max(3, max_nodes // 2)]:
            node_id = f"memory:{engram.id}"
            nodes.append({
                "id": node_id,
                "label": short_label(self._store.one_line_words(engram), 38),
                "kind": "memory",
                "confidence": round(float(engram.source.confidence), 3),
                "strength": round(float(engram.strength), 3),
                "stability": round(float(engram.stability), 3),
                "accessibility": round(float(engram.accessibility), 3),
                "source_type": engram.source.type,
                "created_at": engram.created_at,
            })
            edges.append({
                "source": f"agent:{self.scope.agent_id}",
                "target": node_id,
                "relation": "encodes",
                "strength": round(float(engram.accessibility), 3),
            })

        timeline = build_timeline(continuity, engrams)
        summary = (
            f"{stats.get('engrams_active', 0)} active memories, "
            f"{stats.get('hypomnema_active', 0)} continuity notes, "
            f"{stats.get('connections', 0)} connections"
        )
        snapshot = {
            "version": 1,
            "scope": {
                "agent_id": self.scope.agent_id,
                "person_id": self.scope.person_id,
                "project_scope": self.scope.project_scope,
            },
            "summary": summary,
            "stats": {
                "active_memories": stats.get("engrams_active", 0),
                "continuity_notes": stats.get("hypomnema_active", 0),
                "connections": stats.get("connections", 0),
                "archived": stats.get("archived", 0),
            },
            "nodes": nodes,
            "edges": edges,
            "timeline": timeline,
        }
        snapshot["svg"] = render_identity_svg(snapshot)
        return snapshot

    @_notice_when_older
    @_traced("capture")
    def capture(
        self,
        content: str,
        context: str = "",
        importance: str | float = "auto",
        impact: str = "",
        impact_source: str = "agent",
        signed_as: str = "",
        standing: bool = False,
        author_kind: str = "agent",
        shared: bool = False,
    ) -> str:
        """Capture durable continuity without exposing Mnemos internals.

        ``impact_source`` records who wrote the impact. It defaults to 'agent'
        because the product caller is `mnemos_capture`, which the agent invokes
        mid-conversation with an impact in its own words. Server-internal
        captures that pass a boilerplate impact set this to 'template' so the
        two never blur — the whole point of the field is that an agent-authored
        trace can be told from a generated one after the fact.

        The memory and its note are the agent's words (``author_kind``
        'agent'), signed with ``signed_as`` when the agent gives its model id,
        and otherwise as ``author_model`` resolves it, and marked with the
        harness session.

        They are one object: saved in one transaction, the note pointing at
        the memory, so either id reaches both (``EngramStore.capture_pair``)
        and a correction or a forget acts on both.

        ``standing`` is the agent saying this is how the human wants it to
        work in every session, not just now. The memory is marked standing in
        the same transaction, signed like the capture: it opens every
        briefing and does not fade while marked. Only the agent's choice
        marks it; nothing is read from the words. Code older than the store
        records the words and leaves the mark, and says so.

        ``author_kind`` 'person' is the person's own words, through ``mnemos
        remember``: unsigned (no model is resolved), its impact the person's,
        and never counted as the agent's own."""

        if shared:
            from . import shared_memory
            if self._trace is not None:
                self._trace["shared"] = True
            with bind_origin(self._entry_origin()):
                return shared_memory.capture(
                    content, context=context, agent_id=self.scope.agent_id,
                    model=shared_memory.author_model(self, signed_as), standing=standing,
                )

        if author_kind not in ("agent", "person"):
            raise ValueError(f"author_kind must be 'agent' or 'person', not {author_kind!r}")
        person = author_kind == "person"
        if not content.strip():
            return "Nothing captured: content was empty."

        self._ensure_init()
        assert self._store is not None
        assert self._encoder is not None

        # Run the onboarding guard before this capture writes anything so an
        # existing store is grandfathered on its prior contents, never on the
        # capture currently being made.
        self._onboarding_status()
        self._current_session()

        full_content = content.strip()
        if context.strip():
            full_content = f"{full_content}\n\nContext: {context.strip()}"

        domain = _classify_domain(full_content)
        kind = _classify_kind(full_content)
        tags = _simple_tags(content, context)
        session = harness_session()
        if person:
            author = ""
            impact_source = "person"
        else:
            author = self.author_model(signed_as)
        # The trace row is signed as the capture is: the person's words leave
        # it unsigned, never resolved to whatever model is about.
        self._traced_author(author)
        confidence, salience = _importance_scores(importance, domain)
        # Shift 1: a trace is what the memory changed, and only the agent can
        # say that. When it does not, the field stays empty rather than being
        # filled with a phrase the server chose — a template reads as complete
        # while carrying nothing, which is how a store ends up 76% records.
        # Empty is honest, and the reflection queue asks about it later.
        impact = (impact or "").strip()
        # Code older than the store saves the capture in its own shape
        # (classification, index, vector) and applies no rules that reach
        # other memories: no weighing against beliefs, no links.
        older = self._older_than_store() is not None

        # Finding links and weighing surprise read the store and may call a
        # model, so they happen before the pair's transaction opens.
        engram = self._encoder.prepare(
            content=full_content,
            impact=impact,
            impact_source=impact_source if impact else "",
            kind=kind,
            tags=tags,
            source=SourceType.SESSION,
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
            override_confidence=confidence,
            # Shift 3: the moment something does not fit what is already held
            # is the moment worth encoding deeply. This is now reachable
            # without beliefs or a model, so it no longer has to be skipped.
            # Code older than the store skips it all the same: this step also
            # weighs the capture as evidence for or against beliefs, by rules
            # newer code may have replaced, and older code must never move a
            # belief. The capture itself still lands.
            skip_surprise_detection=older,
            # Links to other memories follow rules newer code may have
            # replaced; maintenance's connection discovery makes them later.
            discover_connections=not older,
            author_kind=author_kind,
            author_model=author,
            author_session=session,
        )
        # The agent's mark, signed as the capture is. Code older than the store
        # records the words and leaves the mark: what a mark does is a rule
        # newer code may have replaced.
        mark = (
            {"by": author, "session": session, "at": datetime.now(timezone.utc).isoformat()}
            if standing and not older else None
        )
        # One capture, one object: the memory and its note land together or
        # not at all, the note pointing at the memory (and marked standing
        # with them, when the agent said so).
        note_id = self._store.save_capture_pair(
            engram,
            content.strip(),
            standing_mark=mark,
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
            source="observed",
            entry_kind="continuity",
            # The notes table's CHECK predates 'person' and SQLite can't widen it in place:
            # the memory's author_kind is the record, and everything that labels the person's words reads it.
            authored_by="unknown" if person else "agent",
            author_id=self.scope.agent_id,
            author_model=author,
            author_session=session,
            domain=domain,
            tags=tags,
            confidence=confidence,
            salience=salience,
            foundational=domain in {"foundational", "identity"},
        )
        self._traced_write(engram.id, note_id)
        # The memory is saved. What follows is bookkeeping, which never fails
        # the call (_after_saving): told its capture failed, an agent captures
        # it again.
        maintenance = ""
        with self._after_saving(f"memory {engram.id}") as failed:
            # The vector, once the pair has committed (see Encoder.finish).
            self._encoder.finish(engram)
            # The first capture is the agent's own: the person's words have
            # their own line in the wake.
            if not person:
                self._record_first_capture(note_id, engram.id, content)
            # Continuity just arrived, so any run of empty packets is over.
            self._set_meta("last_capture_session", str(self._current_session()))
            self._set_meta("empty_context_streak", "0")
            maintenance = self.maintain(auto=True)
        if failed:
            maintenance = _maintenance_stopped(failed[0])

        standing_line = ""
        if mark is not None:
            standing_line = (
                "Standing: yes. It opens every briefing, and it doesn't fade "
                "while it's marked.\n"
            )
        elif standing:
            standing_line = (
                "Standing: not marked. This session's code is older than the "
                "store; after a restart, mark it with "
                f'mnemos_correct(correction="", target_id="{engram.id}", '
                f'action="{_MARK_STANDING}").\n'
            )
        return (
            "Captured continuity.\n"
            f"Memory ID: {engram.id}\n"
            f"Continuity note ID: {note_id}\n"
            f"Scope: {self.scope.agent_id}/{self.scope.person_id}/{self.scope.project_scope}\n"
            f"{self._signed_line(author, signed_as)}\n"
            f"{standing_line}"
            "Maintenance:\n"
            f"{_indent(maintenance)}"
        )

    @_notice_when_older
    @_traced("recall")
    def recall(
        self, query: str, max_results: int = RECALL_RESULTS,
        include_archived: bool = False, standing: bool = False,
    ) -> str:
        from . import shared_memory
        if standing or not query.strip():
            return self._recall_own(query, max_results, include_archived, standing)
        if query.strip().startswith(shared_memory.PREFIX):
            shared = shared_memory.recall(query, agent_id=self.scope.agent_id, session=harness_session())
            return shared or self._recall_own(query, max_results, include_archived, standing)
        own = self._recall_own(query, max_results, include_archived, standing)
        shared = shared_memory.recall(query, agent_id=self.scope.agent_id, session=harness_session())
        return own + "\n\n" + shared if shared else own

    @_traced("cue")
    def _recall_cued(
        self, query: str, max_results: int = RECALL_RESULTS, reinforce: bool = True,
        *, still_current: Callable[[], bool] | None = None,
    ) -> str:
        """What a host brings up by itself with a person's message
        (``_recall_own``), noted as the cue: one ``memory_trace`` row with the
        ids it brought and none of the message's words, so the notebook's mind
        lights as it comes. Only in a conversation: a run nobody is in calls
        ``_recall_own`` itself, a look that leaves nothing."""
        try:
            return self._recall_own(
                query, max_results=max_results, reinforce=reinforce, still_current=still_current,
            )
        finally:
            if still_current is not None and not still_current() and self._trace is not None:
                self._trace["discard"] = True

    def _recall_own(
        self,
        query: str,
        max_results: int = RECALL_RESULTS,
        include_archived: bool = False,
        standing: bool = False,
        reinforce: bool = True,
        *, still_current: Callable[[], bool] | None = None,
    ) -> str:
        """Recall what memory holds for ``query``: the memories, lessons,
        handoffs and journal entries it finds, by their words and by their
        meaning, best first.

        Two rankings (``_recall_rows``): memories and the journal, matched by
        words and by meaning, fused by reciprocal rank, then resonance among
        the memories, and handoffs among themselves; each filtered, then cut,
        ``max_results`` rows in all. It is shown by kind, each group in its
        ranking's order, except that some handoffs are chosen to come first
        (``_handoffs_chosen_first``). A capture's note and memory are one
        object, so a capture comes back once, as its memory.
        A memory's row carries its own words whole, up to
        ``MEMORY_ROW_CHARS``, and the day it was kept; a handoff's, journal
        entry's or note's, up to ``ROW_CHARS``, enough to use without fetching
        it by its id.

        Every handoff in the scope is searched: the ones in use, and the older
        ones a newer handoff replaced, which say so and who left them when.
        One the agent forgot stays gone. A handoff is never a memory: it is
        not reinforced, linked, or given resonance. The journal's entries are
        searched with the memories, as their own group, marked as journal and
        signed: they are the agent's own words, never memories either.

        A dormant memory comes back when the query matches it well, and
        wakes. With ``include_archived``, memories that faded into the
        archive and that the query names come back too, restored, at most
        ``_archive_rows`` of them: restoring is a change, so it stays within
        what the longest answer can show. One the agent forgot, or replaced
        with a correction, never does. A faded memory's id reaches it without
        the flag.

        With ``standing``, every memory marked standing in this scope comes
        back instead, however many: see ``_recall_standing``.

        ``reinforce=False`` is a look that changes nothing: what comes back is
        not strengthened, linked or woken (what a host brings by itself to a
        run nobody is in). The agent's own recall is a use, and reinforces.
        """

        self.last_recall_rows = 0
        if standing:
            self._ensure_init()
            return self._recall_standing(query)
        if not query.strip():
            return "Recall needs a query."

        self._ensure_init()
        assert self._store is not None
        if still_current is not None and not still_current():
            return ""

        # The packet cuts long notes and shows each one's id. Recalling that
        # id returns the note whole (and reinforces it: a look that changes
        # nothing searches for the words instead).
        whole = self._recall_by_id(query.strip()) if reinforce else ""
        if whole:
            self._traced_read(query.strip())
            self.last_recall_rows = 1
            return whole

        found = self._recall_rows(query, max_results)
        if still_current is not None and not still_current():
            return ""
        memories = [result for result in found if result.engram is not None]
        handoffs = [
            result for result in found
            if result.note is not None and result.note.get("entry_kind") == "handoff"
        ]
        journal = [
            result for result in found
            if result.note is not None and result.note.get("entry_kind") == "journal"
        ]
        notes = [
            result for result in found
            if result.note is not None
            and result.note.get("entry_kind") not in ("handoff", "journal")
        ]
        restoring = _archive_rows(max_results) if include_archived else 0
        faded = self._faded_matches(query, restoring) if restoring else []
        restored = [row for match in faded if (row := self._restore_faded(match)) is not None]

        words_only = self._searched_by_words_only()
        if not found and not restored:
            said = (
                "No relevant continuity found, in memory or in the archive."
                if include_archived else "No relevant continuity found."
            )
            # Nothing found by words alone is not nothing there: an empty
            # answer says so whenever meaning search is off, set up or not.
            words_only = words_only or words_only_empty_line(self._meaning_off())
            return f"{said}\n{words_only}" if words_only else said

        self._traced_read(*(result.item_id for result in found))
        lines = [f"Mnemos recall for: {query.strip()}"]
        if words_only:
            lines.append(words_only)
        if memories:
            lines.extend(["", "Durable memories:"])
            signer = self._signer()
            lines.extend(_format_memory(result, query, signer(result.engram)) for result in memories)
        # Whose each one is depends on who reads it: resolved once here, and
        # only when something signed was found (reading the model may read the
        # session's transcript).
        reader, session = (
            (self.author_model(), self._note_session()) if handoffs or journal else ("", "")
        )
        names = self._names() if handoffs or journal else {}
        if handoffs:
            lines.extend(["", "Handoffs:"])
            lines.extend(_format_handoff(result, reader, session, query, names) for result in handoffs)
        if journal:
            lines.extend(["", "Journal:"])
            lines.extend(_format_journal(result, reader, session, query, names) for result in journal)
        if notes:
            lines.extend(["", "Notes:"])
            lines.extend(_format_note(result, query) for result in notes)
        returned = list(memories)
        if restored:
            self._traced_read(*(engram.id for engram in restored))
            one = len(restored) == 1
            lines.extend(["", "From the archive:"])
            signer = self._signer()
            lines.extend(_format_archived(engram, query, signer(engram)) for engram in restored)
            if all(engram.state == "active" for engram in restored):
                lines.append(
                    "It had faded out of ordinary recall; recalling it brought it back."
                    if one
                    else "These had faded out of ordinary recall; recalling them brought them back."
                )
            else:
                lines.append(
                    f"{'It has' if one else 'These have'} faded out of ordinary recall, "
                    f"and this session's code leaves {'it' if one else 'them'} in the archive."
                )
            returned += [
                RetrievalResult(engram=engram, score=0.0, retrieval_path="archive")
                for engram in restored
                if engram.state == "active"
            ]
        # Everything shown is one return, reinforced together, and its first
        # LINKED_TOGETHER memories are linked to each other. What came back
        # from the archive comes last, so it is linked with what recall found
        # beside it while it is among those.
        if reinforce and (still_current is None or still_current()):
            self._reinforce_returned(query, returned)
        self.last_recall_rows = len(found) + len(restored)
        return "\n".join(lines)

    def _recall_rows(self, query: str, max_results: int) -> list[RetrievalResult]:
        """What a recall shows for ``query``, at most ``max_results`` rows:
        everything but handoffs from one search, and ``_handoff_rows`` of them
        from a search of the handoffs alone, the ones
        ``_handoffs_chosen_first`` puts first. What one side can't fill goes to
        the other, so a list comes back short only when the searches find no
        more (each starts from 30 by words and 30 by meaning, and links light
        more).

        On a copy of the real store (L20b, 2026-11-06), one ranking gave a
        15-row list of about 8 memories and 7 handoffs, 87% of those old drafts
        a newer handoff had replaced, and handoffs also took places among the
        30 a search by meaning starts from. A handoff's row is cut short, so
        with 13 memories in the list the fact shows on the page for 47 of 118
        facts rather than 39 on M4's searches and 44 rather than 40 on M5's, for
        about 3,000 more characters a search (L20c). Every old draft stays
        searchable: dropping them frees nearly as much room, but 6 facts the
        store holds only there could then never be found.

        The cue is embedded once, for both searches."""
        assert self._retriever is not None
        max_results = max(1, max_results)
        notes = self._recallable_notes()
        handoffs = [note for note in notes if note.get("entry_kind") == "handoff"]
        others = [note for note in notes if note.get("entry_kind") != "handoff"]
        embedded = {"query_vector": self._retriever.cue_vector(query), "embed": False}
        ranked = (
            self._retrieve(
                query, max_results=max(max_results, HANDOFF_NEAR_RANKS), notes=handoffs,
                only_notes=True, **embedded,
            )
            if handoffs else []
        )
        share = _handoff_rows(max_results)
        chosen = _handoffs_chosen_first(ranked, handoffs, share)
        found = self._retrieve(
            query, max_results=max_results - len(chosen[:share]), notes=others, **embedded,
        )
        return [*found, *chosen[:max(share, max_results - len(found))]]

    def _searched_by_words_only(self) -> str:
        """The line recall adds when meaning search is off in this session
        though the store holds vectors it could have searched; ``""``
        otherwise. A recall that found nothing, or only word matches, must not
        read as a full search: a memory put in other words was never looked
        for. On L15's first pass (Oct 11 2026) 47 of 62 sessions recalled by
        words alone and nothing in what recall returned said so.

        A keyword-only setup (nothing installed, nothing stored) is supported,
        not a fault, and gets no line on every recall; the health card says
        semantic recall is off either way."""
        index = self._embedding_index
        if index is None or index.available or self._store is None:
            return ""
        try:
            stored = int(index.status().get("embeddings_stored") or 0)
            if not stored:
                stored = int(self._store._get_conn().execute(
                    "SELECT COUNT(*) FROM passage_vectors"
                ).fetchone()[0])
        except Exception:
            return ""
        if not stored:
            return ""
        reason = " ".join(
            str(index.unavailable_reason or "the embedding backend failed").split()
        )[:200]
        return (
            f"Meaning search is off in this session ({reason}): only words were "
            "searched, so a memory put in other words can be missing here. "
            "mnemos_health says more."
        )

    def _recallable_notes(self) -> list[dict[str, Any]]:
        """What recall searches that is not a memory: every handoff in this
        scope, in use or older (never one forgotten), any live note with no
        memory of its own, and every journal entry, shaped as the retriever
        reads a note (``entry_kind`` 'journal'). A ranking itself does not know
        the difference; ``_recall_rows`` ranks the handoffs apart."""
        assert self._store is not None
        scope = self._scope_args()
        journal = [
            {
                "id": entry["id"],
                "content": entry["text"],
                "entry_kind": "journal",
                "author_model": entry["model_id"],
                "author_session": entry["session_id"],
                "origin_json": entry.get("origin_json", "{}"),
                "created_at": entry["created_at"],
                "written": entry["written"],
                "mood": entry["mood"],
                "active": 1,
            }
            for entry in self._store.journal_entries(**scope)
        ]
        return [
            *self._store.recallable_handoffs(**scope),
            *self._store.standalone_notes(**scope),
            *journal,
        ]

    def _index_for_recall(
        self,
        budget: int | None = AUTO_INDEX_BUDGET,
        *,
        only: Collection[str] | None = None,
    ) -> dict[str, Any]:
        """Give what recall can return in this scope its passage vectors
        (``index_for_recall``): at most ``budget`` passages, or only the items
        ``only`` names, and never more than ``WRITE_EMBED_SECONDS`` of embedding:
        every call here is inside a session's tool call (a capture, a
        correction, a handoff, a maintain), and a slow or failing provider must
        not hold it. What doesn't fit waits for the scheduled job or
        ``mnemos embeddings index``. A read-only runtime indexes nothing. A
        pass over everything waiting (no ``only``) is recorded for the health
        card; indexing one handoff as it is written is not."""
        if self._read_only:
            return {"items": 0, "passages": 0, "waiting": 0, "skipped": None}
        assert self._store is not None
        return index_for_recall(
            self._store,
            self._embedding_index,
            budget=budget,
            only=only,
            record="mnemos_maintain" if only is None else "",
            seconds=WRITE_EMBED_SECONDS,
            **self._scope_args(),
        )

    def _recall_standing(self, query: str) -> str:
        """Every memory marked standing in this scope: how the human wants
        the agent to work in every session.

        All of them, not a page: the briefing shows the newest five and sends
        the reader here for the rest. Those whose words the query names come
        first, then the newest mark; an empty query lists them newest mark
        first. Each is its own words on one line, as the briefing shows it,
        with its id and who marked it when.

        This lists what the agent marked; it is not a recall for a cue. So,
        like the briefing showing them, it reinforces and links nothing:
        standing memories coming back together is the mark, not a sign they
        belong together.
        """
        assert self._store is not None
        rows = self._store.standing_engrams(**self._scope_args())
        if not rows:
            return (
                "Nothing here is marked standing. Capture it with standing=true, "
                f'or mark a memory by its id: mnemos_correct(correction="", '
                f'target_id="<id>", action="{_MARK_STANDING}").'
            )
        terms = _named_terms(query)
        named = [len(terms & _named_terms(row["content"] or "")) for row in rows]
        order = sorted(range(len(rows)), key=lambda index: (-named[index], index))
        heading = STANDING_LABEL[:-1] + f" ({len(rows)}"
        heading += (
            f', those naming "{query.strip()}" first):' if any(named)
            else ", the newest mark first):"
        )
        lines = [heading]
        for index in order:
            row = rows[index]
            quiet = " It has gone quiet." if row["state"] == "dormant" else ""
            lines.append(f"- {standing_words(row['content'])}")
            lines.append(
                f"  id={row['id']} marked {_mark_signature(row['standing_by'], row['standing_at'])}"
                f"{origin_suffix(row)}.{quiet}"
            )
        self._traced_read(*(row["id"] for row in rows))
        return "\n".join(lines)

    # ── Correcting and forgetting ──
    #
    # A capture is one object: its continuity note and its memory (see
    # EngramStore.save_capture_pair). Every path that corrects or forgets
    # reaches both from whichever one it names, and acts on both, in one
    # transaction, so neither is left saying what the other no longer does.

    def _scope_args(self) -> dict[str, str]:
        return {
            "agent_id": self.scope.agent_id,
            "person_id": self.scope.person_id,
            "project_scope": self.scope.project_scope,
        }

    def _entry_origin(self) -> dict[str, str]:
        """Resolve source provenance without initializing the runtime."""
        origin = current_origin()
        if origin.get("thread_id"):
            if self._store is not None:
                return self._store.entry_origin(**self._scope_args())
            try:
                with closing(ReadOnlyEngramStore(self.db_path)) as source:
                    return source.entry_origin(**self._scope_args())
            except (OSError, sqlite3.Error):
                pass
        return origin

    def _latest(self, pair_id: str) -> str:
        """The id a line of corrections has reached from ``pair_id``: the
        note or memory now standing where it stood, or ``pair_id`` itself when
        no correction replaced it."""
        assert self._store is not None
        scope = self._scope_args()
        current, seen = pair_id, {pair_id}
        while True:
            later = self._store.successor(current, **scope)
            if not later or later in seen:
                return current
            seen.add(later)
            current = later

    def _current_pair(
        self, pair_id: str,
    ) -> tuple[str | None, dict[str, Any] | None, Engram | None, str]:
        """What a correction's id names: ``(kind, note, memory, id acted on)``.

        ``kind`` is 'note' or 'memory' for the half the id names, 'other' for
        a handoff or a report (never half of a pair, never followed), and
        None when nothing in this scope has the id. A note or memory a
        correction already replaced is followed to its current version, so
        an old id reaches the pair in use now and never leaves a second
        replacement live beside the first.

        A memory's id names that memory itself while it's in use, and once it
        has been forgotten, whatever its lineage says. Older code could bring
        back one a correction had replaced: following it would forget the newer
        memory instead of the one named, or as well, when it's named twice.
        """
        assert self._store is not None
        scope = self._scope_args()
        note, engram = self._store.capture_pair(pair_id, **scope)
        if note is None and engram is None:
            return None, None, None, pair_id
        if note is not None and note.get("entry_kind") != "continuity":
            return "other", note, None, pair_id
        kind = "note" if note is not None and note["id"] == pair_id else "memory"
        itself = kind == "memory" and engram is not None and (
            engram.state != "archived" or _let_go(self._store.archive_reason(engram.id) or "")
        )
        current = pair_id if itself else self._latest(pair_id)
        if current != pair_id:
            note, engram = self._store.capture_pair(current, **scope)
        return kind, note, engram, current

    def _pair_members(
        self, note: dict[str, Any] | None, engram: Engram | None,
    ) -> tuple[list[dict[str, Any]], list[Engram]]:
        """Everything holding one pair's words: its note and every active
        note paired with its memory, and its memory. A correction or a forget
        takes them out of use together, so none stays live beside the rest. A
        memory a note only references is not part of it, and neither is a
        note that only references the memory."""
        assert self._store is not None
        scope = self._scope_args()
        notes: dict[str, dict[str, Any]] = {}
        memories: dict[str, Engram] = {}
        if note is not None:
            notes[note["id"]] = note
        if engram is not None:
            memories[engram.id] = engram
            for other in self._store.notes_for_engram(engram.id, **scope):
                notes.setdefault(other["id"], other)
        for held in list(notes.values()):
            engram_id = self._store.pair_memory_id(held)
            if engram_id and engram_id not in memories:
                found = self._store.get_engram_in_scope(engram_id, **scope)
                if found is not None:
                    memories[engram_id] = found
        return list(notes.values()), list(memories.values())

    def _still_held(self, engram: Engram) -> bool:
        """Whether a memory is still there to replace or forget: in use, or
        only faded into the archive. One forgotten or already replaced was
        closed on purpose, and nothing reopens it: its words are never
        carried or copied again."""
        assert self._store is not None
        return (
            engram.state != "archived"
            or self._store.archive_reason(engram.id) in RECALLABLE_ARCHIVE_REASONS
        )

    def _retire(
        self,
        notes: list[dict[str, Any]],
        memories: list[Engram],
        *,
        action: str,
        corrector: str,
        session: str,
        query: str = "",
        reason: str = "",
    ) -> tuple[list[str], list[str]]:
        """Take a pair out of use, in the transaction under way: its active
        notes and the memories it still holds. Both are kept, archived, never
        deleted; each note's revision records who retired it. ``reason`` is
        why, for the notes and the memories alike, when the caller names one
        (the person's forget, ``FORGOTTEN_BY_PERSON``); otherwise the
        correction's action says it. Returns the ids of the notes and the
        memories retired."""
        assert self._store is not None
        note_reason = reason or (
            f"simple correction action={action}" + (f"; query={query}" if query else "")
        )
        retired_notes = []
        for held in notes:
            if held.get("active"):
                self._store.archive_hypomnema_entry(
                    held["id"],
                    reason=note_reason,
                    revised_by=corrector,
                    author_session=session,
                    **self._scope_args(),
                )
                retired_notes.append(held["id"])
        retired_memories = [
            engram.id for engram in memories
            if self._store.retire_engram(engram, reason=reason or f"simple_correction_{action}")
        ]
        self._traced_write(*retired_notes, *retired_memories)
        return retired_notes, retired_memories

    def _forget_pair(
        self,
        note: dict[str, Any] | None,
        engram: Engram | None,
        *,
        action: str,
        corrector: str,
        session: str,
        query: str = "",
        reason: str = "",
        lessons: bool = True,
    ) -> tuple[list[str], list[str]]:
        """Forget acts on the pair: the note and its memory are archived
        together, in one transaction, and nothing is written in their place.

        ``lessons``: the lessons the pair alone taught go with it
        (``_lessons_taught_only_by``), and are among the memories returned.
        A lesson copies the words of the impact it was drawn from, so a
        forgotten memory's words stayed in use, and in recall, through its
        lesson. The agent's verdict that a memory is no longer true passes
        False: what it taught may still hold after the fact has changed."""
        assert self._store is not None
        with self._store.transaction():
            # Recall may have restored the memory since the forget selected it.
            # Retire the pair as it stands now, not a stale archived copy.
            if engram is not None or note is not None:
                key = engram.id if engram is not None else note["id"]
                note, engram = self._store.capture_pair(key, **self._scope_args())
                # A correction keeps its lesson. A memory-only withdrawal
                # can leave a note or lesson to retire, even during this call.
                # So could an older Mnemos, which replaced a memory and left its
                # note active, or brought back one a correction had replaced:
                # only with nothing of the pair still held is there nothing to
                # let go of.
                if (
                    engram is not None and not self._still_held(engram)
                    and (
                        engram.lineage.superseded_by
                        or _archived_by_replacement(self._store.archive_reason(engram.id) or "")
                    )
                    and not self._store.notes_for_engram(engram.id, **self._scope_args())
                ):
                    return [], []
            notes, memories = self._pair_members(note, engram)
            taught = self._lessons_taught_only_by(memories) if lessons else []
            return self._retire(
                notes, memories + taught, action=action, corrector=corrector, session=session,
                query=query, reason=reason,
            )

    def _lessons_taught_only_by(self, memories: list[Engram]) -> list[Engram]:
        """The lessons in use that these memories were distilled into and no
        other memory still held was. A lesson another memory also taught is
        that memory's lesson too, and stays, whoever's words it is in: it
        says what that memory taught, and archiving it would leave that
        memory filed under a lesson out of use."""
        assert self._store is not None
        from .core.types import ConnectionRelation

        scope = self._scope_args()
        going = {memory.id for memory in memories}
        taught: dict[str, Engram] = {}
        for memory in memories:
            for conn in memory.connections:
                if conn.relation != ConnectionRelation.DISTILLED_INTO or conn.target_id in taught:
                    continue
                lesson = self._store.get_engram_in_scope(conn.target_id, **scope)
                if lesson is None or lesson.id in going or not self._still_held(lesson):
                    continue
                others = [
                    row[0] for row in self._store._get_conn().execute(
                        "SELECT source_id FROM connections "
                        "WHERE target_id = ? AND relation = 'distilled_into'",
                        (lesson.id,),
                    ).fetchall()
                    if row[0] not in going
                ]
                held = (self._store.get_engram_in_scope(other, **scope) for other in others)
                if any(other is not None and self._still_held(other) for other in held):
                    continue
                taught[lesson.id] = lesson
        return list(taught.values())

    def _without_lessons(
        self, retired: list[str], named: Engram | None,
    ) -> tuple[list[str], list[str]]:
        """The memories a forget retired, apart from the lessons it took with
        them, and those lessons: each is said on its own line. The memory the
        forget ``named`` is never one of them, lesson or not: forgetting a
        lesson by its id archives that lesson, said as the memory it is."""
        assert self._store is not None
        lessons = []
        for engram_id in retired:
            if named is not None and engram_id == named.id:
                continue
            engram = self._store.get_engram(engram_id)
            if engram is not None and "lesson" in engram.tags:
                lessons.append(engram_id)
        return [i for i in retired if i not in lessons], lessons

    @staticmethod
    def _lessons_line(lessons: list[str]) -> list[str]:
        if not lessons:
            return []
        return [f"The lesson it alone taught, {', '.join(lessons)}, was archived with it."]

    def _note_head(self, note: dict[str, Any] | None) -> str:
        """A note's own words, without a reflection added to them."""
        if note is None:
            return ""
        content = note.get("content") or ""
        return content.split(f"\n\n{self._REFLECTION_MARKER}")[0].strip()

    def _replacement_note(
        self, note: dict[str, Any] | None, correction: str, corrector: str, session: str,
        *, person: bool = False,
    ) -> dict[str, Any]:
        """How a correction's note is written: the agent's words, signed, in
        the place the note it replaces held (its domain, tags, and standing
        as foundational, and a memory it only referenced, which it still
        references), or classified afresh when it replaces no note. The
        person's correction (``person``) is written as their capture's note
        is: unsigned, and not the agent's."""
        assert self._store is not None
        domain = (note or {}).get("domain") or _classify_domain(correction)
        referenced = (
            (note or {}).get("related_engram_id")
            if note is not None and not self._store.pair_memory_id(note) else None
        )
        return {
            **self._scope_args(),
            "source": "observed",
            "entry_kind": "continuity",
            # The notes table's CHECK predates 'person' (see capture): the
            # memory's author_kind is the record.
            "authored_by": "unknown" if person else "agent",
            "author_id": self.scope.agent_id,
            "author_model": corrector,
            "author_session": session,
            "domain": domain,
            "tags": list((note or {}).get("tags") or _simple_tags(correction)),
            "confidence": 0.92,
            "salience": max(0.75, float((note or {}).get("salience") or 0.0)),
            "foundational": (
                bool(note.get("foundational")) if note is not None
                else domain in {"foundational", "identity"}
            ),
            "related_session_id": (note or {}).get("related_session_id"),
            "related_engram_id": referenced,
        }

    def _replace_pair(
        self,
        note: dict[str, Any] | None,
        engram: Engram | None,
        correction: str,
        impact: str,
        *,
        action: str,
        corrector: str,
        session: str,
        older: bool,
        query: str = "",
        person: bool = False,
    ) -> dict[str, Any]:
        """Retire a pair and write the pair that replaces it, in the agent's
        words, in one transaction. With ``person``, they are the person's
        words, written as ``mnemos remember`` writes them (``author_kind``
        'person', unsigned) and superseding exactly as the agent's do.

        Current code also records what was replaced (``record_correction``):
        a ``supersedes`` link and lineage both ways, the old note's successor,
        and a version keeping the old words, signed by whoever corrected,
        written only when the words changed. An impact the agent gives
        becomes a lesson about the mistake. A standing mark on what it
        replaces is carried to the replacement, signed as it was. Code older
        than the store does none of that: it records the agent's words,
        retires what they name, and changes nothing else.

        With no meaning given and none to carry, the replacement's impact is
        left empty: the server never writes its own words where the agent's
        meaning goes (it wrote "Correction to earlier continuity." there).
        """
        assert self._store is not None
        assert self._encoder is not None
        notes, memories = self._pair_members(note, engram)
        held = [memory for memory in memories if self._still_held(memory)]
        live_notes = [entry for entry in notes if entry.get("active")]
        # A paired note cannot authorize replacing a withdrawn memory.
        # A note on its own can still be corrected while active.
        if len(held) != len(memories) or not (held or live_notes):
            raise NothingChanged("Nothing was saved. This memory is no longer held.")
        # What it meant, carried unless the agent says otherwise: this pair's
        # memory first, then any other it still held.
        meanings = sorted(held, key=lambda memory: engram is None or memory.id != engram.id)
        # Any version may put a fact right. What it had taught the one who wrote
        # it is theirs, where each holds its own beliefs, and may hold whatever
        # the fact turned out to be: it stays with them, as a lesson
        # (``_keep_what_it_taught``), and never passes for the corrector's.
        names = self._names()
        anothers = [memory for memory in meanings
                    if memory.author_model and not same_self(memory.author_model, corrector, names)
                    ] if each_version(names) and not person else []
        meanings = [memory for memory in meanings if memory not in anothers]
        meaning, meaning_source, kept = _replacement_impact(impact, *meanings)
        # A standing memory stays standing when its words are corrected: the
        # replacement carries the mark in force, signed as it was. Without it,
        # correcting a rule would quietly take it out of every briefing. Code
        # older than the store leaves the mark with the memory it retires.
        marks = {m.id: mark for m in held if (mark := self._store.standing_mark(m.id))}
        carried = max(marks.values(), key=lambda found: found["at"]) if marks and not older else None

        text = correction.strip()
        replacement = self._encoder.prepare(
            content=text,
            impact=meaning,
            impact_source=meaning_source,
            kind=_classify_kind(correction),
            tags=sorted({"continuity", "correction", *_simple_tags(correction)}),
            source=SourceType.SESSION,
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
            override_confidence=0.92,
            skip_surprise_detection=True,
            discover_connections=not older,
            author_kind="person" if person else "agent",
            author_model=corrector,
            author_session=session,
        )
        # Found before it is archived, what this replaces could be linked to
        # its replacement as merely related. The supersedes link says what
        # joins them.
        replaced = {memory.id for memory in memories}
        replacement.connections = [
            link for link in replacement.connections if link.target_id not in replaced
        ]

        words_before: str | None = None
        resolution_before = 1.0
        if not older:
            # Set on the memory itself, so a later save of it keeps it.
            replacement.lineage.supersedes = [memory.id for memory in held]
            # The words it replaces, taken only from what is still held: a
            # memory already forgotten or replaced is never copied again.
            said = {self._note_head(note), (engram.content or "").strip() if engram else ""}
            if text not in said:
                if engram is not None and engram.id in {memory.id for memory in held}:
                    words_before, resolution_before = engram.content, engram.resolution
                elif note is not None and note["id"] in {entry["id"] for entry in live_notes}:
                    words_before = self._note_head(note)

        lesson_id: str | None = None
        with self._store.transaction():
            # Preparation runs outside the write lock. Check the inputs again
            # before saving even a lesson from the version we read.
            changed = "Nothing was saved. The memory or its standing changed during correction."
            scope = self._scope_args()
            for memory in held:
                fresh = self._store.get_engram_in_scope(memory.id, **scope)
                if (
                    fresh is None or not self._still_held(fresh)
                    # Back from the archive: what was read says it's out of use,
                    # so it would stay in use beside its replacement. One that
                    # only went quiet, faded or woke is replaced all the same.
                    or (memory.state == "archived" and fresh.state != "archived")
                    or fresh.lineage.superseded_by != memory.lineage.superseded_by
                    or fresh.content != memory.content or fresh.impact != memory.impact
                    or fresh.impact_source != memory.impact_source
                    or self._store.standing_mark(memory.id) != marks.get(memory.id)
                ):
                    raise NothingChanged(changed)
            for entry in live_notes:
                current = self._store.get_hypomnema_entry(entry["id"], active_only=True, **scope)
                if (
                    current is None or current["content"] != entry["content"]
                    or self._store.pair_memory_id(current) != self._store.pair_memory_id(entry)
                ):
                    raise NothingChanged(changed)
            taught = [] if older else [self._keep_what_it_taught(memory) for memory in anothers]
            retired_notes, retired_memories = self._retire(
                notes, memories, action=action, corrector=corrector, session=session, query=query,
            )
            note_id = self._store.save_capture_pair(
                replacement, text, standing_mark=carried,
                **self._replacement_note(note, correction, corrector, session, person=person),
            )
            if not older:
                self._store.record_correction(
                    note_id=note_id,
                    engram_id=replacement.id,
                    replaced_notes=retired_notes,
                    replaced_engrams=retired_memories,
                    words_before=words_before,
                    resolution_before=resolution_before,
                    author_model=corrector,
                    author_session=session,
                )
                if (impact or "").strip() and not person:
                    # A lesson about the mistake, in the agent's own words
                    # (only those make a lesson), drawn from the correction,
                    # which its supersedes link joins to the memory it fixed.
                    from .consolidation.softening import _create_or_reinforce_lesson

                    lesson_id = _create_or_reinforce_lesson(
                        replacement, self._store, {},
                        author_model=corrector, author_session=session,
                    )
        self._traced_write(replacement.id, note_id, lesson_id)
        # The vector, once everything above has committed (Encoder.finish):
        # bookkeeping, which never fails the call (_after_saving).
        with self._after_saving(f"correction {replacement.id}"):
            self._encoder.finish(replacement)

        said_lines = [line for line in taught if line]
        if kept:
            said_lines.append(kept)
        if carried is not None:
            said_lines.append("It stays standing: the replacement carries the mark.")
        elif marks:
            said_lines.append(
                "It was standing, and this session's code leaves the mark with the "
                "memory it replaced. After a restart, mark the new one: "
                f'mnemos_correct(correction="", target_id="{replacement.id}", '
                f'action="{_MARK_STANDING}").'
            )
        if lesson_id:
            said_lines.append(f"What it means now became a lesson about the mistake: {lesson_id}")
        elif (impact or "").strip() and older:
            said_lines.append("Filing it as a lesson waits for current Mnemos.")
        return {"note_id": note_id, "engram_id": replacement.id, "lines": said_lines}

    def _keep_what_it_taught(self, memory: Engram) -> str:
        """Before a correction retires another version's memory, keep what it
        had changed in its writer as that one's own lesson, as softening does
        when a memory fades: however short, signed as the memory was, from its
        day, and still what its writer wakes to. The line that says what became
        of it, or ``""`` when it had meant nothing of the writer's own."""
        assert self._store is not None
        from .consolidation.softening import _create_or_reinforce_lesson

        meant, _, _ = _replacement_impact("", memory)
        if not meant or memory.author_kind != "agent" or memory.impact_source != "agent":
            return ""
        whose = called(memory.author_model, self._names())
        made: dict[str, int] = {}
        lesson_id = _create_or_reinforce_lesson(
            memory, self._store, made, author_model=memory.author_model,
            author_session=memory.author_session, origin=memory.origin, shortest=1,
        )
        lesson = self._store.get_engram(lesson_id) if lesson_id else None
        if lesson is None:  # a lesson already, or nothing to find it by
            return f"What it had meant to {whose} stays with the old memory."
        lesson.impact_source = "agent"
        if made.get("lessons_created"):
            lesson.created_at = memory.created_at
        self._store.save_engram(lesson)
        self._traced_write(lesson_id)
        return f'What it had taught {whose} stays theirs, as a lesson: "{" ".join(meant.split())}"'

    def _correct_other_note(
        self,
        note: dict[str, Any],
        correction: str,
        action: str,
        impact: str,
        *,
        corrector: str,
        session: str,
        query: str = "",
    ) -> str:
        """A handoff or a report a correction names: changed in place, as
        before. Neither is half of a capture's pair."""
        assert self._store is not None
        closest = "closest " if query else ""
        if action in _FORGET_ACTIONS:
            # One crowded out still comes back to the session that wrote it,
            # until it is forgotten; one replaced or forgotten never does.
            if not note.get("active") and handoff_retirement(note) != "retired":
                return f"Nothing was archived: note {note['id']} is no longer active."
            self._store.archive_hypomnema_entry(
                note["id"],
                reason=f"simple correction action={action}" + (f"; query={query}" if query else ""),
                revised_by=corrector,
                author_session=session,
                **self._scope_args(),
            )
            self._traced_write(note["id"])
            return f"Archived {closest}continuity note {note['id']}."
        self._store.revise_hypomnema_entry(
            note["id"],
            correction,
            reason="simple correction" + (f" query={query}" if query else ""),
            **self._scope_args(),
            confidence=0.92,
            salience=0.75,
            author_model=corrector,
            revised_by=corrector,
            author_session=session,
        )
        self._traced_write(note["id"])
        # The revision dropped its passages with its old words. Index the new
        # words now, within the write's budget; if they don't fit, the note
        # waits with no passages, never found by its old meaning. That is
        # bookkeeping, and never fails the call (_after_saving).
        with self._after_saving(f"revision of note {note['id']}"):
            self._index_for_recall(budget=None, only={note["id"]})
        if (impact or "").strip():
            return (
                f"Updated {closest}continuity note {note['id']}.\n"
                "The impact was not saved: this note does not hold one."
            )
        return f"Updated {closest}continuity note {note['id']}."

    def _set_standing(
        self,
        target: str,
        *,
        mark: bool,
        words_given: bool,
        older: bool,
        corrector: str,
        session: str,
    ) -> str:
        """Mark the memory an id names standing, or unmark it.

        Standing is how the human wants the agent to work in every session.
        Only the flag and its signature (who, in which session, when) change:
        no words, no version, no pair, no state. The id may be the memory's
        or its note's, since the two are one capture; one a correction
        replaced reaches its current version. Only a memory in use can be
        marked: one forgotten stays forgotten, and one that faded into the
        archive is brought back by recalling its id first. Code older than the
        store changes nothing: what a mark does is a rule newer code may have
        replaced. Words given with the call (a correction, an impact) are not
        used, and the result says so.
        """
        assert self._store is not None
        verb = "marked" if mark else "unmarked"
        unused = (
            f"Your words weren't used: {'marking' if mark else 'unmarking'} changes no words."
            if words_given else ""
        )

        def said(*lines: str) -> str:
            return "\n".join(line for line in (*lines, unused) if line)

        if not target:
            return said(f"Nothing was {verb}: give the memory's id as target_id.")
        if target.startswith("belief_"):
            return said(f"Nothing was {verb}: {target} is a belief, and only a memory can be standing.")
        kind, note, engram, current = self._current_pair(target)
        if kind is None:
            return said(f"Nothing was {verb}: no note or memory {target} is held here.")
        if kind == "other":
            what = "handoff" if (note or {}).get("entry_kind") == "handoff" else "maintenance report"
            return said(f"Nothing was {verb}: {target} is a {what}, not a memory.")
        if engram is None:
            return said(
                f"Nothing was {verb}: note {current} has no memory of its own. "
                "Correct it in the same words to give it one, then mark that."
            )
        followed = (
            f"{'Note' if kind == 'note' else 'Memory'} {target} had been replaced by a "
            f"correction; this acted on its current version."
            if current != target else ""
        )
        if mark and engram.state == "archived":
            if self._store.archive_reason(engram.id) in RECALLABLE_ARCHIVE_REASONS:
                return said(
                    f"Nothing was marked: memory {engram.id} has faded into the archive. "
                    "Recall it by its id to bring it back, then mark it.",
                    followed,
                )
            return said(f"Nothing was marked: memory {engram.id} was forgotten.", followed)
        if older:
            return said(
                f"Nothing was {verb}: this session's code is older than the store, "
                "and leaves standing marks to current Mnemos.",
                followed,
            )
        before = self._store.standing_mark(engram.id)
        if mark and before is not None:
            return said(
                f"Memory {engram.id} was already standing, marked "
                f"{_mark_signature(before['by'], before['at'])}. Nothing changed.",
                followed,
            )
        if not mark and before is None:
            return said(f"Memory {engram.id} wasn't standing. Nothing changed.", followed)
        self._store.set_standing(engram.id, mark, by=corrector, session=session)
        self._traced_write(engram.id)
        if mark:
            head = (
                f"Marked memory {engram.id} standing. It opens the section on who "
                "you're with in every session's packet, and it doesn't fade while "
                "it's marked."
            )
        else:
            head = (
                f"Unmarked memory {engram.id}: it's no longer standing, and it fades "
                "like any other memory again."
            )
        return said(head, "Its words and history are unchanged.", followed, self._signed_line(corrector))

    def _correct_belief(
        self,
        belief_id: str,
        correction: str,
        action: str,
        impact: str,
        *,
        signed_as: str,
        older: bool,
    ) -> str:
        """Correct a belief the correction names by its id: the one way a
        correction changes a belief. A word shared with a belief never does.

        Forget retires it; a correction replaces it with the agent's words,
        formed as a belief the agent states is formed (at 40%), the old one
        retired and pointing at it. Only a belief the agent stated can be
        changed this way. Code older than the store changes no belief: the
        words are captured as continuity, and the belief is left as it is.
        """
        assert self._store is not None
        from .core.belief import Belief

        belief = self._store.get_belief(belief_id)
        if belief is None or belief.agent_id != self.scope.agent_id:
            return f"Nothing was changed: no belief {belief_id} is held here."
        shown = " ".join((belief.content or "").split())[:80]
        if belief.superseded_by:
            return f'Nothing was changed: the belief "{shown}" was already retired.'
        if belief.source != "agent":
            return (
                f'Nothing was changed: the belief "{shown}" is not one you '
                "stated, so a correction cannot retire or rewrite it."
            )
        # The rule reflect keeps: a belief is its own model's to keep, retire
        # or rewrite. A correction let another kind of model replace one that
        # reflect refused to let it retire.
        author = self.author_model(signed_as)
        names = self._names()
        anyones = not belief.author_model and not self._no_ones("")
        if not anyones and not author:
            return self._not_signed(belief, "correction")
        if not anyones and not same_self(author, belief.author_model, names):
            gone = each_version(names) and not self._still_here(belief.author_model)
            return (
                f"{self._not_yours(belief, 'keep, retire or rewrite')} Nothing was changed."
                + (f" To hold it yourself, mnemos_reflect takes its id. {_TAKE_UP}"
                   if not belief.author_model or same_mind(author, belief.author_model, names) else "")
                + ((" If" if self._no_ones(belief.author_model) else " They haven't been here lately, so if")
                   + " your person wants it gone, that's theirs to do, in their own terminal: "
                   + command_for(self.scope, "forget", belief.id, elsewhere=True) if gone else "")
            )
        text = correction.strip()
        left = f'The belief "{shown}" is left as it is: this session\'s code changes no belief.'
        if older:
            if not text:
                return left
            captured = self.capture(
                text,
                context=f"Correction of the belief {belief_id}.",
                importance="high",
                impact=impact,
                signed_as=signed_as,
            )
            return f"{left} Your words were captured as continuity.\n{captured}"
        if action in _FORGET_ACTIONS:
            self._store.supersede_belief(
                belief.id,
                reason="retired by the agent's correction" + (f": {text}" if text else ""),
            )
            self._traced_write(belief.id)
            return (
                f'Retired the belief "{shown}". It no longer shapes your '
                "context; it is kept, with its history."
            )
        replacement = Belief(
            agent_id=self.scope.agent_id,
            content=text,
            confidence=0.4,
            domain=belief.domain,
            supporting_engram_ids=list(belief.supporting_engram_ids),
            source="agent",
            author_model=author,
            author_session=harness_session(),
        )
        replacement.replaces(belief)
        belief.revise(0.0, f"corrected by the agent: {text}")
        belief.superseded_by = replacement.id
        with self._store.transaction():
            self._store.save_belief(replacement)
            self._store.save_belief(belief)
        self._traced_write(belief.id, replacement.id)
        lines = [
            f'Replaced the belief "{shown}" with your words: "{text}".',
            f"Belief ID: {replacement.id}. It starts at 40%, as a belief formed "
            "from your words does; the old one is kept, retired, with its history.",
        ]
        if (impact or "").strip():
            lines.append("The impact was not saved: a belief does not hold one.")
        return "\n".join(lines)

    @_notice_when_older
    @_traced("correct")
    def correct(
        self,
        correction: str,
        target_id: str = "",
        query: str = "",
        action: str = "update",
        impact: str = "",
        signed_as: str = "",
    ) -> str:
        """Correct, supersede, or archive stale memory.

        What a capture wrote is one object, its continuity note and its
        memory, and every path reaches both from whichever one it names: the
        note's id, the memory's id, or a query whose words name the note (or,
        to forget, the memory). A correction retires the pair and writes the
        replacement pair in the agent's words; a forget retires the pair and
        writes nothing. Either happens in one transaction. The old pair is
        kept, archived, never deleted. An id a correction already replaced
        reaches its current version, so correcting or forgetting twice never
        leaves two live. A belief changes only when named by its id
        (``belief_...``).

        ``impact`` is what the corrected memory means now, in the agent's own
        words, and it becomes a lesson about the mistake. Left empty, the
        replacement keeps what the memory it replaces meant, and the result
        says so.

        ``action`` 'mark_standing' or 'unmark_standing' marks the memory an
        id names standing, or unmarks it (``_set_standing``): the mark and its
        signature change, and nothing else. A correction of a standing memory
        keeps it standing: the replacement carries the mark.

        Current code records what a correction replaced: a ``supersedes`` link
        and lineage both ways, the old note's successor, and a version keeping
        the old words, written only when the words changed. Code older than
        the store records the agent's words and retires what they name, and
        changes nothing else.

        The correction is the agent's words: the replacement pair and its
        version are signed with ``signed_as`` when the agent gives its model
        id, and marked with the harness session, as is each retired note's
        revision.
        """

        from . import shared_memory
        target_id = _id_named(target_id)
        if target_id.startswith(shared_memory.PREFIX):
            if self._trace is not None:
                self._trace["shared"] = True
            with bind_origin(self._entry_origin()):
                return shared_memory.correct(
                    target_id, correction, action=(action or "update").strip().lower(),
                    agent_id=self.scope.agent_id, model=shared_memory.author_model(self, signed_as),
                )

        action = (action or "").strip().lower() or "update"
        forget = action in _FORGET_ACTIONS
        marking = action in _STANDING_ACTIONS
        if not correction.strip() and not forget and not marking:
            return "Correction needs replacement text or a forget/archive action."

        self._ensure_init()
        assert self._store is not None
        assert self._encoder is not None
        corrector = self.author_model(signed_as)
        session = harness_session()
        self._traced_author(corrector)
        signing = {"corrector": corrector, "session": session}
        target = target_id
        # Code older than the store records the agent's words and applies no
        # rules: a correction still retires what it names and writes its
        # replacement, without links to other memories, lineage, versions or
        # lessons.
        older = self._older_than_store() is not None

        if marking:
            return self._set_standing(
                target,
                mark=action == _MARK_STANDING,
                words_given=bool(correction.strip() or (impact or "").strip()),
                older=older,
                **signing,
            )

        if target.startswith("belief_"):
            return self._correct_belief(
                target, correction, action, impact, signed_as=signed_as, older=older,
            )

        if target:
            kind, note, engram, current = self._current_pair(target)
            if kind == "other":
                return self._correct_other_note(note, correction, action, impact, **signing)
            if kind is not None:
                theirs = anothers_lesson(engram, corrector, self._names())
                if theirs:
                    return theirs
                label = "Note" if kind == "note" else "Memory"
                followed = (
                    f"{label} {target} had already been replaced by a correction; "
                    "this acted on its current version."
                    if current != target else ""
                )
                if forget:
                    retired_notes, retired_memories = self._forget_pair(
                        note, engram, action=action, **signing,
                    )
                    retired_memories, lessons = self._without_lessons(retired_memories, engram)
                    if not retired_notes and not retired_memories:
                        if lessons:
                            lines = [f"{label} {current} was already archived."]
                        else:
                            lines = [f"Nothing was archived: {label.lower()} {current} was already archived."]
                    elif kind == "note":
                        lines = [f"Archived continuity note {current}."]
                        if retired_memories:
                            lines.append(f"Its memory {', '.join(retired_memories)} was archived with it.")
                    else:
                        lines = [f"Archived memory {current}."]
                        if retired_notes:
                            lines.append(f"Its continuity note {', '.join(retired_notes)} was archived with it.")
                    lines += self._lessons_line(lessons)
                    return "\n".join(lines + ([followed] if followed else []))

                by_note = kind == "note"
                # What it means: the agent's words, carried, or nothing.
                try:
                    result = self._replace_pair(
                        note, engram, correction, impact, action=action, older=older, **signing,
                    )
                except NothingChanged as why:
                    return str(why)
                if by_note:
                    lines = [
                        f"Updated continuity note {current}.",
                        f"Continuity note ID: {result['note_id']}",
                        f"Memory ID: {result['engram_id']}",
                    ]
                else:
                    lines = [
                        f"Archived memory {current} and captured correction {result['engram_id']}.",
                        f"Correction: {correction.strip()}",
                        f"Continuity note ID: {result['note_id']}",
                    ]
                if followed:
                    lines.insert(1, followed)
                return "\n".join(lines + result["lines"])
            if not query.strip():
                # An id that names nothing here changes nothing, and nothing is
                # kept in its place. It used to fall through to what a call with
                # no id does: the correction was captured as a new memory, with
                # no word that the id was unknown, so the one it meant to
                # replace stayed in use beside it, saying the old thing.
                return (
                    f"Nothing was {'archived' if forget else 'changed'}: no memory or note here "
                    f"has the id {target}. Recall shows each one's id; or give a query that names it."
                )

        search_text = query.strip() or correction.strip()
        query_text = query.strip()
        if query_text:
            # A handoff is replaced by writing a new one. A correction found
            # by searching must never land on one: it would overwrite the
            # agent's exact note with the correction text, or forget it.
            # And it lands only on a note the query names. The closest note is
            # not close when nothing is: "forget the zeppelin schedule"
            # archived a note about a reading.
            # Every active note is searched, whatever its memory's state: a
            # pair that went quiet or faded still holds the words, and left in
            # place it would come back beside the correction when woken. A
            # pair an earlier correction retired has an inactive note.
            # A memory let go of or replaced on its own leaves its note active
            # but out of use with it. A correction lands on the next note the
            # words name, or is captured, and is never lost to that one
            # (``held_only``). A forget still finishes putting it away.
            matches = _named_matches(query_text, self._store.search_hypomnema(
                query_text,
                **self._scope_args(),
                limit=10,
                exclude_kinds=("handoff",),
                live_only=False,
                held_only=not forget,
            ), lambda note: note.get("content") or "")
            if matches:
                match = matches[0]
                # What else the query names: the agent decides whether those
                # say the same old thing.
                others = [
                    other for other in matches[1:]
                    if other.get("id") != match["id"]
                    and other.get("active", 1)
                    and other.get("entry_kind") != "handoff"
                ][:3]
                also = [
                    "Other notes this also names: if they say the same old thing, "
                    "correct them too (target_id).",
                    *(
                        f'- {other["id"]}: "{" ".join(str(other.get("content") or "").split())[:80]}"'
                        for other in others
                    ),
                ] if others and not forget else []
                note, engram = self._store.capture_pair(match["id"], **self._scope_args())
                theirs = anothers_lesson(engram, corrector, self._names())
                if theirs:
                    return theirs
                if note is not None and note.get("entry_kind") != "continuity":
                    said = self._correct_other_note(
                        note, correction, action, impact, query=query_text, **signing,
                    )
                    maintenance = self._maintain_after_saving(f"correction of note {note['id']}")
                    return "\n".join([said, "Maintenance:", _indent(maintenance), *also])
                if forget:
                    retired_notes, retired_memories = self._forget_pair(
                        note, engram, action=action, query=query_text, **signing,
                    )
                    if not retired_notes and not retired_memories:
                        return "Nothing was archived. The matching note is no longer held."
                    maintenance = self._maintain_after_saving(f"forget of note {match['id']}")
                    retired_memories, lessons = self._without_lessons(retired_memories, engram)
                    lines = [f"Archived closest continuity note {match['id']}."]
                    if retired_memories:
                        lines.append(f"Its memory {', '.join(retired_memories)} was archived with it.")
                    lines += self._lessons_line(lessons)
                    return "\n".join([*lines, "Maintenance:", _indent(maintenance)])

                try:
                    result = self._replace_pair(
                        note, engram, correction, impact,
                        action=action, older=older, query=query_text, **signing,
                    )
                except NothingChanged as why:
                    return str(why)
                maintenance = self._maintain_after_saving(f"correction {result['engram_id']}")
                return "\n".join([
                    f"Updated closest continuity note {match['id']}.",
                    f"Memory ID: {result['engram_id']}",
                    f"Continuity note ID: {result['note_id']}",
                    *result["lines"],
                    "Maintenance:",
                    _indent(maintenance),
                    *also,
                ])

        if forget:
            # Finding a memory in order to forget it is not returning it to
            # anyone, so nothing here is reinforced.
            matches = _named_matches(
                search_text,
                self._retrieve(search_text, max_results=1) if search_text else [],
                lambda r: f"{r.engram.content or ''} {r.engram.impact or ''}",
            )
            if matches:
                engram = matches[0].engram
                theirs = anothers_lesson(engram, corrector, self._names())
                if theirs:
                    return theirs
                retired_notes, retired_memories = self._forget_pair(
                    None, engram, action=action, **signing,
                )
                if not retired_notes and not retired_memories:
                    return "Nothing was archived. The matching memory is no longer held."
                lines = [f"Archived closest matching memory {engram.id}."]
                if retired_notes:
                    lines.append(f"Its continuity note {', '.join(retired_notes)} was archived with it.")
                lines += self._lessons_line(self._without_lessons(retired_memories, engram)[1])
                return "\n".join(lines)
            # Forgetting acts only on what the words name, and never captures.
            if not search_text:
                return "Nothing was archived: give the ID as target_id, or a query that names it."
            return (
                f'Nothing was archived: no note or memory matched "{search_text}" '
                "closely enough. To forget one, give its ID as target_id."
            )

        captured = self.capture(
            correction.strip(),
            # Kept with the memory's words, so with no query it names none.
            context="Correction supplied through mnemos_correct."
            + (f" Prior query: {query_text}" if query_text else ""),
            importance="high",
            impact=impact,
            signed_as=signed_as,
        )
        if query_text:
            return (
                f'No continuity note matched "{query_text}" closely enough, so none was '
                f"changed; the correction was captured as new continuity.\n{captured}"
            )
        return captured

    # ── A memory, by its id: the person's commands ──
    #
    # `mnemos search`, `mnemos correct ID TEXT` and `mnemos forget ID`, and
    # `mnemos interface`, which answers them for an app the person uses. A
    # search changes nothing. A correction or a forget acts on exactly the
    # memory its id names, as the person saw it: an id unknown here, archived,
    # or replaced by a correction since changes nothing and says which, and is
    # never followed to a version the person hasn't seen. Run by the person
    # (``person``: outside an agent's shell) they are the person's words and
    # the person's forget; in an agent's shell, the agent's, signed as its
    # correction is.

    def search_memories(
        self, query: str, max_results: int = SEARCH_RESULTS,
    ) -> list[RetrievalResult]:
        """The memories recall finds for ``query``, best first, at most
        ``max_results``: recall's own ranking (``_retrieve``), by meaning and
        by words, over the memories alone (no handoffs, notes or journal).

        It writes nothing. Recall reinforces what it returns because the agent
        was shown it: a memory it finds wakes, strengthens and is linked with
        what came back beside it. A person looking through the memory is not
        the agent remembering, so nothing found here is woken, strengthened or
        linked. An archived memory is never among the results, and asking
        never creates a store."""
        if not query.strip():
            return []
        if self._store is None and not self.db_path.exists():
            return []
        self._ensure_init()
        return self._retrieve(query, max_results=max_results)

    def _memory_named(self, memory_id: str) -> tuple[dict[str, Any] | None, Engram]:
        """The pair a correction or a forget by id acts on: the memory
        ``memory_id`` names (or whose note it names: the two are one capture)
        and its note, when the memory is in use here. Raises
        ``NothingChanged`` with the reason otherwise: no such memory here, one
        replaced by a correction (naming the version now in use), or one
        already archived."""
        assert self._store is not None
        target = (memory_id or "").strip()
        if not target:
            raise NothingChanged("Give the id of the memory.")
        scope = self._scope_args()
        note, engram = self._store.capture_pair(target, **scope)
        if engram is None or (note is not None and note.get("entry_kind") != "continuity"):
            raise NothingChanged(f"No memory {target} is held here.")
        if engram.state == "archived":
            current = self._latest(engram.id)
            if current != engram.id and self._store.engram_state_in_scope(current, **scope) in (
                "active", "dormant",
            ):
                raise NothingChanged(
                    f"Memory {engram.id} was replaced by a correction; "
                    f"its current version is {current}."
                )
            raise NothingChanged(f"Memory {engram.id} is already archived.")
        return note, engram

    @_traced("correct")
    def correct_memory(
        self, memory_id: str, words: str, *, person: bool, signed_as: str = "",
    ) -> dict[str, Any]:
        """Replace the memory ``memory_id`` names with ``words``, as a
        correction by id does (``_replace_pair``): the old pair archived,
        never deleted, and superseded by the new one (the link, the lineage
        both ways, the version keeping the old words), the new one keeping
        what the old one meant and its standing mark.

        ``person``: the person's correction (``mnemos correct`` outside an
        agent's shell), written as ``mnemos remember`` writes their words:
        ``author_kind`` 'person', unsigned. The agent wakes with it once
        ("<name> corrected a memory of mine; it now says: ..."). Otherwise the
        agent's, signed with ``signed_as`` or as ``author_model`` resolves it.

        Returns ``{"id": <the new memory>, "replaces": <the one it replaced>,
        "corrected": <when, ISO 8601 UTC>}``. Raises ``NothingChanged`` when
        there are no words or the id names no memory in use here; nothing is
        written then, and a store that isn't there is never made."""
        text = (words or "").strip()
        if not text:
            raise NothingChanged("A correction needs the memory's new words.")
        if self._store is None and not self.db_path.exists():
            raise NothingChanged(f"No memory {(memory_id or '').strip()} is held here.")
        self._ensure_init()
        assert self._store is not None
        # Signed before anything can refuse: the call's trace row is the
        # person's too, never resolved to whatever model is about.
        corrector = "" if person else self.author_model(signed_as)
        session = harness_session()
        self._traced_author(corrector)
        note, engram = self._memory_named(memory_id)
        theirs = "" if person else anothers_lesson(engram, corrector, self._names())
        if theirs:
            raise NothingChanged(theirs)
        result = self._replace_pair(
            note, engram, text, "",
            action="update",
            corrector=corrector,
            session=session,
            older=self._older_than_store() is not None,
            person=person,
        )
        replacement = self._store.get_engram(result["engram_id"])
        return {
            "id": result["engram_id"],
            "replaces": engram.id,
            "corrected": utc_iso(replacement.created_at if replacement else None),
        }

    @_traced("correct")
    def forget_memory(
        self, memory_id: str, *, person: bool, signed_as: str = "",
    ) -> dict[str, Any]:
        """Forget the memory ``memory_id`` names, as a forget by id does
        (``_forget_pair``): the memory and its note archived together, never
        deleted, and nothing written in their place. It never comes back:
        not by recall's words or meaning, nor its id, nor the archive.

        ``person``: the person's forget (``mnemos forget`` outside an agent's
        shell), archived as ``FORGOTTEN_BY_PERSON``. The agent's next full
        wake says once that its person let a memory go, and when, never the
        words. Otherwise the agent's forget, signed as its correction is.

        Returns ``{"id": <the memory>, "state": "archived", "forgotten": <when,
        ISO 8601 UTC>}``. Raises ``NothingChanged`` when the id names no
        memory in use here; nothing is written then, and a store that isn't
        there is never made.

        Where each version of a model holds its own beliefs, one whose holder
        is gone is the person's to let go (``_forget_belief_left_behind``)."""
        if self._store is None and not self.db_path.exists():
            raise NothingChanged(f"No memory {(memory_id or '').strip()} is held here.")
        self._ensure_init()
        assert self._store is not None
        corrector = "" if person else self.author_model(signed_as)
        session = harness_session()
        self._traced_author(corrector)
        named = (memory_id or "").strip()
        if person and named.startswith("belief_") and each_version(self._names()):
            return self._forget_belief_left_behind(named)
        note, engram = self._memory_named(memory_id)
        theirs = "" if person else anothers_lesson(engram, corrector, self._names())
        if theirs:
            raise NothingChanged(theirs)
        notes, memories = self._forget_pair(
            note, engram,
            action="forget",
            corrector=corrector,
            session=session,
            reason=FORGOTTEN_BY_PERSON if person else "",
        )
        if not notes and not memories:
            raise NothingChanged(f"Memory {engram.id} is already archived.")
        return {
            "id": engram.id,
            "state": "archived",
            "forgotten": utc_iso(self._store.archived_at(engram.id)),
        }

    def _forget_belief_left_behind(self, belief_id: str) -> dict[str, Any]:
        """The person lets go of a belief whose holder is gone, where each
        version of a model holds its own. A belief changes only by the verdict of
        the one who holds it, so while that version still comes here it is the
        one to ask. Once it hasn't lately, no one is left who could, as no one is
        for a belief nobody signed, or one signed with what every version is
        called, and the person decides. The belief is retired, kept with its
        history, and nobody wakes to it any more."""
        assert self._store is not None
        belief = self._store.get_belief(belief_id)
        if belief is None or belief.agent_id != self.scope.agent_id:
            raise NothingChanged(f"No belief {belief_id} is held here.")
        if belief.superseded_by:
            raise NothingChanged(f"Belief {belief_id} was already let go or rewritten.")
        no_ones = self._no_ones(belief.author_model)
        whose = "" if no_ones else called(belief.author_model, self._names())
        if whose and self._still_here(belief.author_model):
            raise NothingChanged(
                f"This belief is {whose}'s to keep or let go, "
                "and they were here lately: ask them. Nothing was changed."
            )
        self._store.supersede_belief(
            belief.id, reason="let go by the person" + (f", {whose} no longer being here" if whose else ""),
        )
        self._traced_write(belief.id)
        return {"id": belief.id, "state": "retired", "forgotten": datetime.now(timezone.utc).isoformat()}

    def _still_here(self, model: str) -> bool:
        """Whether there's any sign of that version of a model lately, anywhere
        this agent has a memory: something it signed (``_written_lately``), by a
        name no one has placed too (``WentBy.whose``), or a session that
        introduced itself as it."""
        assert self._store is not None
        names = self._names()
        if self._no_ones(model):
            return False  # no one signs with it any more
        since = (datetime.now(timezone.utc) - RESIDENT_LATELY).isoformat()
        went_by = WentBy(self._store, self.scope.agent_id)
        wrote = self._written_lately(names, anywhere=True)
        came = {ran for said in went_by.introduced.values() for at, ran, _ in said if at >= since}
        came |= set(map(went_by.whose, wrote))
        return model_version(model, names) in wrote | {model_version(ran, names) for ran in came}

    @_traced("maintain")
    def maintain(self, deep: bool = False, auto: bool = False) -> str:
        """Run the best available maintenance without requiring setup.

        Automatic maintenance (``auto``: what a capture or a correction asks
        for) runs in a process of its own, after the call has answered
        (``_maintain_later``). On a real store the cycle took 12 to 60
        seconds, and a capture waited for all of it before it could answer;
        meanwhile its writes held the store's lock, and other sessions'
        captures waited behind them. What the call itself needs, the
        catch-up of recall's meaning index, still happens here."""

        self._ensure_init()
        assert self._store is not None

        requested_deep = bool(deep)
        # Code older than the store runs none of the passes (decay, linking,
        # softening, lessons, questions, beliefs, identity), whose rules the
        # newer code has replaced. The agent's own writes do not come through
        # here and still land.
        store_minimum = self._older_than_store()
        if store_minimum is not None:
            # Automatic maintenance is reported inside another tool's result,
            # which ends with the notice itself; say it once, there.
            completed = (
                "no maintenance; this code is older than the store"
                if auto
                else f"no maintenance. {OLDER_CODE_MESSAGE}"
            )
            return "\n".join([
                f"Requested: {'deep' if requested_deep else 'standard'}",
                "Cycle: skipped",
                f"Completed: {completed}",
                f"Code: version {MAINTENANCE_CODE_VERSION}; the store needs {store_minimum} or newer",
                "Passes: none",
            ])

        if auto and self._upkeep_waits:
            # Recall's index catches up all the same, so what this call kept
            # can be found by meaning: the call's own work, not the cycle's.
            return "\n".join([
                "Requested: standard",
                "Cycle: skipped",
                "Completed: no maintenance in a run nobody is in; it waits for a conversation",
                "Passes: none",
                *_index_lines(self._index_for_recall(AUTO_INDEX_BUDGET)),
            ])

        if auto and not requested_deep and self._maintains_later():
            return self._maintain_later()

        from . import shared_memory
        shared_memory.maintain()

        can_run_deep = requested_deep and self._llm_client is not None
        # config={} meant the whole consolidation block in ~/.mnemos/config.json
        # was never applied — decay_rate, thresholds and min_idle_minutes all
        # silently fell back to hardcoded defaults.
        try:
            daemon_config = load_config()
        except Exception:
            daemon_config = {}
        daemon = ConsolidationDaemon(
            store=self._store,
            config=daemon_config,
            llm_client=self._llm_client if can_run_deep else None,
            embedding_index=self._embedding_index,
            agent_model_hint=self._agent_model_hint,
        )
        # Automatic maintenance rides on reads (context) and writes (capture,
        # correct). Those fire many times a session, so they honour the
        # activity gate; an explicit maintain request always runs.
        stats = daemon.run_cycle(
            deep=can_run_deep,
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
            respect_gate=auto,
        )
        pass_errors = [key for key in stats if key.endswith("_error")]
        if self._host_mutation_active and pass_errors:
            summary = ", ".join(f"{key}={stats[key]}" for key in pass_errors)
            raise RuntimeError(f"host maintenance failed: {summary}")
        # Recall's meaning index catches up on every call, whether or not the
        # cycle ran (see _index_for_recall): a little at a time when automatic,
        # everything waiting when asked for.
        index_budget = AUTO_INDEX_BUDGET if auto else None
        if stats.get("skipped"):
            return "\n".join([
                f"Requested: {'deep' if requested_deep else 'standard'}",
                "Cycle: skipped",
                "Completed: no maintenance needed yet (ran recently)",
                "Passes: none",
                *_index_lines(self._index_for_recall(index_budget)),
            ])
        # A capture that code from before pairs took after this code opened
        # the store names its memory only as a reference; the store's one-time
        # pairing has run by then. Paired here, by the same rule, before the
        # questions that reach a memory through its pair.
        try:
            self._traced_write(*self._store.link_capture_pairs(**self._scope_args()))
        except Exception:
            if self._host_mutation_active:
                raise
        promotion = self._promote_candidates()
        promoted = promotion["promoted"]
        # Maintenance proposes reflections; it never answers them.
        try:
            # Hygiene first: a store written before excerpts were dropped can
            # still hold a frozen copy of a memory the human asked to forget.
            self._store.purge_stale_reflections()
            # And a question no longer asked (the contradiction question)
            # stops waiting, so it never holds a memory's one place in line.
            self._store.purge_retired_reflections()
            # A fact still waiting in 0.6.0's words would tell doubt to answer
            # still_true.
            self._store.reword_waiting_reflections(
                "fact", _OLD_STILL_TRUE_QUESTION, _STILL_TRUE_QUESTION,
            )
            self._enqueue_lesson_reflections(stats.get("softening") or {})
            self._enqueue_impact_reflections(limit=2)
            # Judgement the agent alone can do, proposed rarely: whether a
            # belief it holds still holds, and whether an idea it keeps
            # returning to is one. The packet's ≤2 cap and one question per
            # cycle each keep these from ever becoming a chore.
            self._enqueue_belief_reflections(limit=1)
            try:
                self._enqueue_returning_idea()
            except Exception as exc:
                if self._host_mutation_active:
                    raise
                logging.getLogger(__name__).warning(
                    "No returning idea was noticed: %s: %s", type(exc).__name__, exc,
                )
                self._set_meta("ideas_noticed_at", datetime.now(timezone.utc).isoformat())
        except Exception:
            if self._host_mutation_active:
                raise

        # Dream journal: narrate the cycle when it did meaningful work, as the
        # scheduled `mnemos consolidate` does (``report_cycle``). The import
        # stays local so a journal failure can never break maintenance.
        self.last_dream_note_id = None
        self.last_dream_narrative = None
        dream_status = "skipped (nothing noteworthy)"
        try:
            from .dream_journal import report_cycle

            note_id, narrative = report_cycle(self._store, self.scope, stats, promoted)
            if narrative:
                self.last_dream_note_id = note_id
                self.last_dream_narrative = narrative
                self._traced_write(note_id)
                dream_status = "updated"
        except Exception:
            if self._host_mutation_active:
                raise
            dream_status = "skipped (write failed)"

        if can_run_deep:
            completed = "model-assisted deep maintenance completed"
        elif requested_deep:
            completed = "local deterministic maintenance completed; model-assisted deep pass unavailable"
        else:
            completed = "local deterministic maintenance completed"

        model_note = "dedicated model available" if self._llm_client else "no dedicated model configured"
        if requested_deep and not can_run_deep:
            model_note += "; deep requested, ran local deterministic maintenance"
        elif not requested_deep:
            model_note += "; ran local deterministic maintenance"
        if auto:
            model_note += " during normal use"

        lines = [
            f"Requested: {'deep' if requested_deep else 'standard'}",
            f"Cycle: {stats.get('cycle_type', 'shallow')}",
            f"Completed: {completed}",
            f"Passes: {', '.join(stats.get('passes_run', [])) or 'none'}",
            *_promotion_lines(promotion),
            f"Model path: {model_note}",
            f"Upkeep's report: {dream_status}",
            # After the passes, so lessons this cycle distilled are indexed too.
            *_index_lines(self._index_for_recall(index_budget)),
        ]
        errors = [key for key in stats if key.endswith("_error")]
        for key in errors:
            lines.append(f"{key}: {stats[key]}")
        return "\n".join(lines)

    def _maintains_later(self) -> bool:
        """Whether this call's automatic maintenance goes to the background.
        Not in the background process itself, nor inside a host mutation or a
        caller's transaction, whose maintenance belongs to their one durable
        operation; nor when MNEMOS_MAINTENANCE=inline says so."""
        if self._upkeep_inline or self._host_mutation_active or self._read_only:
            return False
        if self._store is not None and getattr(self._store, "_transaction_depth", 0):
            return False
        return not _upkeep_inline()

    def _maintain_later(self) -> str:
        """Start this scope's automatic maintenance in the background when it
        is due and no other process is running it, and say so; catch recall's
        meaning index up here first, so what this call wrote is findable by
        meaning when it answers. Runs it here only if the process can't be
        started."""
        assert self._store is not None
        index_lines = _index_lines(self._index_for_recall(AUTO_INDEX_BUDGET))
        failed = self._last_upkeep_failure()
        claim = self._claim_upkeep()
        if claim == "claimed":
            if _spawn_upkeep(self.scope, self._upkeep_token, dedicated_model=self._use_dedicated_model):
                return "\n".join([
                    "Requested: standard",
                    "Cycle: started in the background",
                    "Completed: the cycle runs in its own process, after this call",
                    "Passes: in the background",
                    *failed,
                    *index_lines,
                ])
            self._release_upkeep()
            self._upkeep_inline = True
            try:
                return self.maintain(auto=True)
            finally:
                self._upkeep_inline = False
        completed = {
            "not due": "no maintenance needed yet (ran recently)",
            "running": "another process is running this memory's maintenance now",
            "busy": "the store was busy; the next call starts it",
        }[claim]
        return "\n".join([
            "Requested: standard",
            "Cycle: skipped",
            f"Completed: {completed}",
            "Passes: none",
            *failed,
            *index_lines,
        ])

    def _claim_upkeep(self) -> str:
        """Claim this scope's automatic maintenance (``claim_upkeep``) when it
        is due (the activity gate) and no other process holds the claim, a
        capture's or the scheduled job's: "claimed", "not due", "running", or
        "busy" when the store's lock couldn't be had. Two captures in
        different sessions within a cycle's run used to start a cycle each,
        and the two fought over the lock."""
        assert self._store is not None
        try:
            config = load_config()
        except Exception:
            config = {}
        gate = ConsolidationDaemon(store=self._store, config=config)
        token = secrets.token_hex(8)
        taken = claim_upkeep(
            self._store,
            self._meta_key(_UPKEEP_CLAIM),
            token,
            due=lambda: gate._should_run(
                self.scope.agent_id, self.scope.person_id, self.scope.project_scope,
            ),
        )
        if taken == "claimed":
            self._upkeep_token = token
        return taken

    def _release_upkeep(self) -> None:
        """Give up this scope's claim on its automatic maintenance, if it is
        still the one this runtime took (``release_upkeep``)."""
        self._ensure_init()
        assert self._store is not None
        release_upkeep(self._store, self._meta_key(_UPKEEP_CLAIM), self._upkeep_token)

    def _last_upkeep_failure(self) -> list[str]:
        """The line saying what went wrong with the last maintenance run in
        the background, until one goes right; none otherwise."""
        try:
            failure = json.loads(self._get_meta(_UPKEEP_FAILED) or "{}")
        except (ValueError, TypeError, sqlite3.Error):
            return []
        if not isinstance(failure, dict) or not failure.get("error"):
            return []
        return [f"Last background maintenance ({failure.get('at', '')[:16]}): {failure['error']}"]

    def polish_dream(self, note_id: str, polished: str) -> bool:
        """Apply a host-model polish to a dream note. Returns False on any failure."""

        text = (polished or "").strip()
        if not text or len(text) > 900:
            return False
        try:
            from .dream_journal import polish_dream_entry

            self._ensure_init()
            polish_dream_entry(self._store, self.scope, note_id, text)
            return True
        except Exception:
            return False

    def health(self) -> dict[str, Any]:
        """Read-only snapshot of this scope's memory health.

        Unlike context(), this never runs maintenance, never bumps the
        session counter, and never writes onboarding or verification meta.
        Safe to call any number of times without changing the store.
        """

        # _ensure_init() builds the schema, so calling it here would create a
        # database as a side effect of a tool annotated readOnlyHint=True.
        # On a scope with no store yet, report that instead of creating one.
        if not self.db_path.exists():
            return {
                "scope": {
                    "agent_id": self.scope.agent_id,
                    "person_id": self.scope.person_id,
                    "project_scope": self.scope.project_scope,
                },
                "store": {
                    "db_path": str(self.db_path),
                    "exists": False,
                    "size_bytes": 0,
                },
                "code": self.code_versions(),
                "note": (
                    "No memory store exists for this scope yet. It is created "
                    "on first capture, not by reading health."
                ),
            }

        self._ensure_init()
        assert self._store is not None

        stats = self._stats()
        db_path = self.db_path
        size_bytes = db_path.stat().st_size if db_path.exists() else 0
        states = _state_counts(stats)

        last_cycle: dict[str, Any] | None = None
        runs = self._store.get_consolidation_runs(
            "cycle", limit=1, agent_id=self.scope.agent_id,
            person_id=self.scope.person_id, project_scope=self.scope.project_scope,
        )
        if runs:
            row = runs[0]
            cycle_stats = row.get("stats") or {}
            substrate = cycle_stats.get("substrate") or {}
            last_cycle = {
                "completed_at": row.get("completed_at"),
                "cycle_type": cycle_stats.get("cycle_type"),
                "passes_run": list(cycle_stats.get("passes_run") or []),
                "substrate_model": substrate.get("model"),
                "substrate_provider": substrate.get("provider"),
            }

        # persist=False keeps the onboarding probe write-free: it only
        # reads meta and stats, never records a stage transition.
        status = self._onboarding_status(persist=False)

        verified_at_meta = self._get_meta("verified_at")
        if verified_at_meta == "skipped":
            verification_status = "skipped"
            verified_at = None
        elif verified_at_meta is not None:
            verification_status = "verified"
            verified_at = verified_at_meta
        elif self._get_meta("first_capture") is not None:
            verification_status = "pending"
            verified_at = None
        else:
            verification_status = "not-started"
            verified_at = None

        dream = fetch_active_dream_entry(self._store, self.scope)
        dream_last_written_at = self._get_meta("dream_last_written_at")
        dream_excerpt: str | None = None
        if dream:
            dream_excerpt = " ".join(str(dream.get("content", "")).split())[:60]
            if dream_last_written_at is None:
                dream_last_written_at = dream.get("last_revised_at")

        latest_handoff = self._store.get_latest_handoff(
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
            active_only=False,
        )
        handoff_health = {
            "id": latest_handoff.get("id") if latest_handoff else None,
            "active": bool(latest_handoff.get("active")) if latest_handoff else False,
            "last_saved_at": latest_handoff.get("created_at") if latest_handoff else None,
            "last_surfaced_at": (
                latest_handoff.get("last_surfaced_at") if latest_handoff else None
            ),
            "delivery_count": int(latest_handoff.get("surface_count", 0)) if latest_handoff else 0,
            "authored_by": latest_handoff.get("authored_by") if latest_handoff else None,
            "author_id": latest_handoff.get("author_id") if latest_handoff else None,
            "author_model": latest_handoff.get("author_model") if latest_handoff else None,
        }

        return {
            "scope": {
                "agent_id": self.scope.agent_id,
                "person_id": self.scope.person_id,
                "project_scope": self.scope.project_scope,
            },
            "store": {
                "db_path": str(db_path),
                "size_bytes": int(size_bytes),
            },
            # Which rules this process maintains memory by, and the newest
            # version that has opened the store. A long-running session can
            # be older than the store, and then it no longer maintains it.
            "code": self.code_versions(),
            "counts": {
                **states,
                "continuity_notes_active": stats.get("hypomnema_active", 0),
                # Kept apart from missing ones: a note whose memory went quiet
                # or faded is hidden until the memory comes back.
                "continuity_notes_hidden": note_counts(
                    self._store, **self._scope_args()
                )["hidden"],
                "continuity_notes_foundational": stats.get("hypomnema_foundational", 0),
                # Notes ready to become memories, and notes promotion made
                # memories of (a capture's note is its memory's from the
                # start, and is neither).
                "continuity_notes_promotion_candidates": stats.get(
                    "hypomnema_promotion_candidates", 0
                ),
                "continuity_notes_promoted": stats.get("hypomnema_promoted", 0),
                "connections": stats.get("connections", 0),
                "beliefs_active": stats.get("beliefs_active", 0),
            },
            # The rule a note becomes a memory by, and the notes ready now,
            # each with the rule's two numbers.
            "promotion": self._promotion_health(stats),
            "last_cycle": last_cycle,
            # This session's own introduction. The scope's last one belongs
            # to whichever session made it (on a real store, a Grok session's)
            # and says nothing about who is asking.
            "identity": self._identity_health(),
            "onboarding": {
                "stage": status["stage"],
                "session": int(self._get_meta("session_counter", "0") or 0),
            },
            "verification": {
                "status": verification_status,
                "verified_at": verified_at,
            },
            "dream": {
                "last_written_at": dream_last_written_at,
                "excerpt": dream_excerpt,
            },
            "handoff": handoff_health,
            # The journal's entries, the notes by each author, and replies that
            # have not yet reached a waking packet. Counts only: no attention
            # rule hangs on them.
            "journal": self._store.journal_and_note_counts(**self._scope_args()),
            "continuity": self.continuity_signals(),
            "unreachable": self.unreachable_memories(),
            # Memory held in this file that no read path reaches. Without this
            # the card counted only the scoped rows, and a store holding
            # thousands of quarantined memories reported a healthy few hundred.
            "legacy": self.legacy_counts(),
            "semantic": self.semantic_status(),
            # The last pass over everything waiting for recall's meaning index,
            # by whichever process ran it (the scheduled job, maintenance, the
            # command): the card says when it could embed nothing.
            "recall_index": self.recall_index_status(),
            # What should be moving and whether it is: each check's expected
            # and seen, and a flag for whatever stalled for more than a day.
            "watchdog": self.watchdog(),
        }

    def _promotion_health(self, stats: dict[str, Any]) -> dict[str, Any]:
        """Promotion as the health card reports it (WP-R12): the rule (how
        many revisions by the agent, in how many sessions), how many notes
        are ready to become memories and how many promotion made (from
        ``stats``, the scope's own), and the first ``PROMOTION_LINES`` ready
        ones with the rule's two numbers. Reads only."""
        assert self._store is not None
        ready = self._store.get_hypomnema_promotion_candidates(
            **self._scope_args(), limit=PROMOTION_LINES,
        )
        return {
            "rule": {"revisions": PROMOTION_REVISIONS, "sessions": PROMOTION_SESSIONS},
            "candidates": int(stats.get("hypomnema_promotion_candidates", 0)),
            "promoted": int(stats.get("hypomnema_promoted", 0)),
            "ready": [
                {
                    "id": note["id"],
                    "revised_by_agent": int(note["revised_by_agent"]),
                    "used_in_sessions": int(note["used_in_sessions"]),
                }
                for note in ready
            ],
        }

    def watchdog(self) -> dict[str, Any]:
        """What should be moving in this scope, and whether it is (see
        mnemos/watchdog.py): questions nobody answers, a maintenance report the
        briefing cannot find, maintenance that changes nothing, lesson questions
        waiting their turn, what waits for recall's meaning index, sessions on
        older code. Each check says what it expected and what it saw, and one
        stalled for more than a day is flagged with the command that fixes or
        inspects it. Reads only, and never creates a store."""
        if not self.db_path.exists():
            return {"checked_at": None, "checks": {}, "flags": []}
        self._ensure_init()
        assert self._store is not None
        return watch(self._store, **self._scope_args(), index=self._embedding_index)

    def recall_index_status(self) -> dict[str, Any] | None:
        """The last pass over everything waiting for recall's meaning index in
        this scope (``index_for_recall``), or None when none has run. Reads."""
        raw = self._get_meta(RECALL_INDEX_META)
        try:
            status = json.loads(raw) if raw else None
        except (TypeError, ValueError):
            return None
        return status if isinstance(status, dict) else None

    def _identity_health(self) -> dict[str, Any]:
        """Who this session introduced itself as, for health and doctor."""
        model, name = self.session_identity()
        return {
            "session": harness_session() or None,
            "model": model or None,
            "name": name or None,
        }

    def memory_counts(self) -> dict[str, int]:
        """How many memories this scope holds in each state, as the health
        card counts them (and `mnemos doctor`, from the same numbers).
        Read-only."""
        return _state_counts(self._stats())

    def unreachable_memories(self) -> dict[str, Any]:
        """Memories stored in this scope that an ordinary recall never returns,
        and the one call that does. Read-only.

        Dormant ones are not among them: a strong match brings those back.
        Forgotten or replaced ones are not either: nothing brings those back,
        by the agent's own choice. What is left faded into the archive.
        """
        self._ensure_init()
        assert self._store is not None
        return {
            "count": self._store.count_faded(
                agent_id=self.scope.agent_id,
                person_id=self.scope.person_id,
                project_scope=self.scope.project_scope,
            ),
            "command": UNREACHABLE_COMMAND,
        }

    def semantic_status(self, verify: bool = False) -> dict[str, Any]:
        """Whether recall can seed by meaning in this process, and why not.

        Semantic recall is optional, so an install silently has it or not,
        and a failed import used to look exactly like a missing package.
        This is the one answer both the health card and `mnemos doctor`
        print. ``verify`` embeds a probe first (a model load on first use), so
        "on" reflects a real embedding rather than a successful import.
        """
        self._ensure_init()
        assert self._store is not None
        index = self._embedding_index
        if index is None:
            return {
                "active": False, "backend": None, "model": None,
                "reason": "this runtime has no embedding index",
                "verified": False, "last_error": None,
                "embeddings_stored": 0, "embeddings_usable": 0,
                "embeddings_by_model": {},
            }
        if verify:
            index.verify()
        status = index.status(candidate_ids=self._store.active_engram_ids(
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
        ))
        # Handoffs are found by meaning only once they have passages.
        handoff_ids = [note["id"] for note in self._store.recallable_handoffs(**self._scope_args())]
        status["handoffs"] = len(handoff_ids)
        status["handoffs_searchable"] = (
            len(index.passage_hashes(handoff_ids)) if status.get("active") else 0
        )
        return status

    def _retrieve(
        self,
        query: str,
        max_results: int = 5,
        *,
        notes: list[dict[str, Any]] | None = None,
        exclude: Collection[str] = (),
        only_notes: bool = False,
        query_vector: Sequence[float] | None = None,
        embed: bool = True,
    ) -> list[RetrievalResult]:
        """What recall finds for ``query``, best first, at most
        ``max_results``: memories, and ``notes`` ranked with them, or the
        ``notes`` alone with ``only_notes``. ``query_vector`` and ``embed`` are
        the retriever's: for a caller that searches one query twice.

        Filtered, then cut. The retriever drops what is not this scope's, or
        is in ``exclude`` (already shown), before it takes the first
        ``max_results``, so what a filter drops is replaced from the ranking.
        Cut first, as it was, a recall asked for five could return one while
        more matches waited below. A match found by meaning alone is kept like
        any other: it used to be dropped unless it shared a word with the
        query or scored 1.35, which one found by meaning seldom did.

        Finding changes nothing. Reconsolidating inside retrieval strengthened
        results a filter then dropped, which no one was ever shown, so a
        caller reinforces only what it returns, with ``_reinforce_returned``.
        """
        assert self._store is not None
        assert self._retriever is not None
        emotional_state = self._store.get_latest_emotional_state(self.scope.agent_id)
        excluded = set(exclude)

        def keep(result: RetrievalResult) -> bool:
            if result.item_id in excluded:
                return False
            if result.engram is None:
                return True  # a note, read from this scope by id
            return self._engram_visible_in_current_scope(result.engram.id)

        return self._retriever.retrieve(
            cue=query,
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
            max_results=max(1, max_results),
            emotional_state=emotional_state,
            reconsolidate_results=False,
            keep=keep,
            notes=notes,
            only_notes=only_notes,
            query_vector=query_vector,
            embed=embed,
        )

    def _reinforce_returned(self, query: str, memories: list[Any]) -> None:
        """Reconsolidate the memories a result shows the reader, and no others,
        linking the first ``LINKED_TOGETHER`` of them to each other
        (``ReactiveRetriever.reinforce``).

        Each is reinforced at most once per session: the Claude Code session
        (``CLAUDE_CODE_SESSION_ID``) when there is one, otherwise this server
        process. Code older than the store reinforces nothing: how a return
        strengthens a memory is a rule newer code may have replaced.
        """
        if not memories or self._older_than_store() is not None:
            return
        assert self._retriever is not None
        self._retriever.reinforce(
            memories,
            query,
            agent_id=self.scope.agent_id,
            session=harness_session(),
        )

    def _engram_visible_in_current_scope(self, engram_id: str) -> bool:
        """Respect hypomnema person/project scope for durable memories.

        Thin wrapper over the store's shared visibility check, so this path and
        ``build_context_packet`` cannot disagree about whose memory an engram
        is. See ``EngramStore.engram_visible_in_scope``.
        """
        assert self._store is not None
        return self._store.engram_visible_in_scope(
            engram_id,
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
        )

    def _promote_candidates(self, limit: int = PROMOTIONS_PER_CYCLE) -> dict[str, Any]:
        """Make memories of the notes the agent kept coming back to, at most
        ``limit`` of them, the most used first, and say what was found.

        A note is ready when the agent revised it and recalled it in more
        than one session (``get_hypomnema_promotion_candidates``), never
        because of its age, its length or a score its words earned. Only the
        agent's own notes are: promoted, a note's words become a memory's.

        The memory holds the note's words and the note's meaning, which is
        none: a note has no place for what it changed. So the memory's
        meaning stays empty, and the impact pass asks the agent for it later,
        as it asks any memory without one; it reaches the memory through the
        note it is now paired with. Promotion used to write "Stable
        continuity promoted during simple maintenance." there: Mnemos's words
        where only the agent's belong. Nothing is summarised or reworded.

        A note that references a memory is never a candidate: marking it
        promoted into that memory paired it with a memory no capture wrote
        together with it.

        Promoting applies a rule, so code older than the store promotes
        nothing. Returns ``{"candidates": [...], "promoted": n}``: each
        candidate's id, the rule's two numbers (``revised_by_agent``,
        ``used_in_sessions``) and, when it was promoted, its memory's id.
        """
        assert self._store is not None
        assert self._encoder is not None
        if self._older_than_store() is not None:
            return {"candidates": [], "promoted": 0}
        candidates = self._store.get_hypomnema_promotion_candidates(
            agent_id=self.scope.agent_id,
            person_id=self.scope.person_id,
            project_scope=self.scope.project_scope,
            limit=None,
        )
        found = [
            {
                "id": entry["id"],
                "revised_by_agent": int(entry["revised_by_agent"]),
                "used_in_sessions": int(entry["used_in_sessions"]),
                "memory_id": None,
            }
            for entry in candidates
        ]
        promoted = 0
        for entry, said in zip(candidates[:max(0, limit)], found):
            # The memory holds the note's words, so it keeps the note's
            # author and signature: only the agent's notes get here, and one
            # of any other kind would not be claimed for the agent.
            # Preserve gaps in the historical snapshot too: neither today's
            # hook registration nor the maintaining task is evidence for them.
            with bind_origin({}):
                engram = self._encoder.prepare(
                    content=entry["content"],
                    kind="semantic",
                    tags=["continuity", "promoted", *entry.get("tags", [])],
                    source=SourceType.BACKGROUND,
                    agent_id=self.scope.agent_id,
                    person_id=self.scope.person_id,
                    project_scope=self.scope.project_scope,
                    override_confidence=float(entry["confidence"]),
                    skip_surprise_detection=True,
                    author_kind={"agent": "agent", "system": "system"}.get(
                        entry.get("authored_by") or "", "unknown"
                    ),
                    author_model=entry.get("author_model") or "",
                    author_session=entry.get("author_session") or "",
                )
                engram.origin = stored_origin(entry)
                self._store.save_engram(engram)
                self._encoder.finish(engram)
            self._traced_write(engram.id)
            self._store.mark_hypomnema_promoted(entry["id"], engram.id)
            said["memory_id"] = engram.id
            promoted += 1
        return {"candidates": found, "promoted": promoted}


def _times(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _promotion_lines(promotion: dict[str, Any]) -> list[str]:
    """What a maintenance cycle's promotion did, for its report: how many
    notes were ready to become memories and how many did, then each one
    with the rule's two numbers, and the memory it became. The rule is said
    once, so the numbers can be read against it."""
    candidates = promotion.get("candidates") or []
    promoted = int(promotion.get("promoted") or 0)
    if not candidates:
        return [f"Promoted continuity notes: {promoted} of 0 candidates"]
    lines = [
        f"Promoted continuity notes: {promoted} of "
        f"{_times(len(candidates), 'candidate', 'candidates')} "
        f"(each revised at least {_times(PROMOTION_REVISIONS, 'time', 'times')} "
        f"and recalled in at least {_times(PROMOTION_SESSIONS, 'session', 'sessions')}; "
        f"{PROMOTIONS_PER_CYCLE} at most a cycle)"
    ]
    for found in candidates[:PROMOTION_LINES]:
        became = (
            f"; now memory {found['memory_id']}" if found.get("memory_id")
            else "; waits for the next cycle"
        )
        lines.append(
            f"  - note {found['id']}: revised "
            f"{_times(found['revised_by_agent'], 'time', 'times')}, recalled in "
            f"{_times(found['used_in_sessions'], 'session', 'sessions')}{became}"
        )
    if len(candidates) > PROMOTION_LINES:
        lines.append(f"  - and {len(candidates) - PROMOTION_LINES} more")
    return lines


def _importance_scores(importance: str | float, domain: str) -> tuple[float, float]:
    if isinstance(importance, (float, int)):
        normalized_score = min(max(float(importance), 0.0), 1.0)
        confidence = min(max(0.55 + (normalized_score * 0.4), 0.55), 0.95)
        salience = min(max(0.35 + (normalized_score * 0.55), 0.35), 0.9)
        return confidence, salience

    normalized = str(importance).strip().lower()
    if normalized in {"low", "minor"}:
        return 0.72, 0.45
    if normalized in {"high", "important", "critical"}:
        return 0.92, 0.82
    if domain in {"foundational", "identity"}:
        return 0.9, 0.8
    if domain in {"recurring", "long-arc"}:
        return 0.86, 0.72
    return 0.82, 0.66


# Phrases the server itself writes into `impact` (mnemos/core/placeholders.py).
# They fill the column but are not traces of how understanding changed, so an
# engram carrying only one of these still needs the agent's own words.
_TEMPLATED_IMPACTS = TEMPLATED_IMPACTS


def _replacement_impact(impact: str, *replaced: Engram | None) -> tuple[str, str, str]:
    """What a correction's replacement means: (impact, impact_source, note).

    An impact given with the correction is the agent's own words, labelled as
    capture labels them. Without one, the replacement keeps what the memory
    it replaces meant (``replaced`` is newest first), with that meaning's own
    source: a correction usually fixes a detail, not the meaning. A
    placeholder is never carried as meaning. When there is nothing true to
    carry, the impact stays empty, as a capture's does without one: the
    server's own words there ("Correction to earlier continuity.") were no
    one's meaning, and no lesson could ever come from them. ``note`` is the
    result line saying what was kept, so the agent can notice a meaning that
    no longer holds.
    """
    given = (impact or "").strip()
    if given:
        return given, "agent", ""
    for engram in replaced:
        if engram is None:
            continue
        kept = (engram.impact or "").strip()
        if kept and not is_templated(kept, engram.impact_source):
            shown = " ".join(kept.split())
            end = "" if shown.endswith((".", "!", "?")) else "."
            return kept, engram.impact_source, (
                f'Kept what it meant: "{shown}"{end} '
                "If that has changed, correct it with a new impact."
            )
    return "", "", ""


def _cut_from(words: str | None, encoded: str | None) -> bool:
    """Whether ``words`` are exactly what the model-less softening made of
    ``encoded`` (``_rule_based_soften``, in either of its two forms): then the
    cut words came from those, and restoring them loses nothing written
    since. Words at encoding that were cut themselves prove nothing."""
    from .consolidation.softening import _RULE_BASED_TAILS, _rule_based_soften

    words = (words or "").strip()
    encoded = (encoded or "").strip()
    if not encoded or encoded == words or encoded.endswith(_RULE_BASED_TAILS):
        return False
    return words in (_rule_based_soften(encoded, 1.0), _rule_based_soften(encoded, 0.0))


def _row_words(text: str, query: str, limit: int = ROW_CHARS) -> str:
    """An item's words for its row in an answer to ``query``: its opening, up
    to ``limit`` characters, as ``_own_words`` gives it; or, when a passage
    further in holds a word of the query the opening doesn't, a short opening,
    " … ", and that passage (the one holding the most such words, then the
    most of the query's words, the first of equals), as meaning search reads
    it (``passages``)."""
    words = " ".join((text or "").split(_CAPTURE_CONTEXT, 1)[0].split())
    opening = _own_words(words, limit)
    wanted = {word.lower() for word in search_words(query or "")}
    if not wanted or len(words) <= limit:
        return opening

    def held(passage: str) -> set[str]:
        return wanted & {word.lower() for word in fts_words(passage, min_len=1)}

    shown = held(opening)
    best, best_key = "", (0, 0)
    for window in passages(words)[1:]:
        found = held(window)
        key = (len(found - shown), len(found))
        if key > best_key:
            best, best_key = window, key
    start = words.find(best) if best_key[0] else -1
    if start < 0:
        return opening
    end = start + len(best)
    head = _own_words(words, ROW_OPENING_CHARS)
    if start <= len(head.rstrip("…")):
        # The passage begins inside the opening: the opening runs on to its end.
        shown_words = words[:end]
    else:
        shown_words = f"{head.rstrip('…').rstrip(' ,;:')} … {best}"
    if end >= len(words):
        return shown_words
    # More follows: after a whole sentence, set apart from its full stop.
    return shown_words + (" …" if shown_words.endswith((".", "!", "?")) else "…")


def _own_words(text: str, limit: int = ROW_CHARS) -> str:
    """Up to ``limit`` characters of an item's own words, on one line: a
    memory's words without the context its capture keeps after them, cut at a
    word boundary and ended with "…" when there is more."""
    words = " ".join((text or "").split(_CAPTURE_CONTEXT, 1)[0].split())
    if len(words) <= limit:
        return words
    cut = words.rfind(" ", 0, limit)
    cut = cut if cut > limit // 2 else limit - 1
    return words[:cut].rstrip(" ,;:") + "…"


def _format_continuity(entry: dict[str, Any], query: str) -> str:
    """A note the query's words found, after the packet: which of them it
    holds (up to three), as recall's rows say it, not a relative score."""
    held = {word.lower() for word in fts_words(entry["content"] or "", min_len=1)}
    words = [word for word in search_words(query) if word.lower() in held][:MATCHED_WORDS]
    return (
        f"- [{'words: ' + ', '.join(words) if words else 'words'}] {_row_words(entry['content'], query)}\n"
        f"  id={entry['id']} domain={entry['domain']} confidence={entry['confidence']:.2f} "
        f"{note_signature(entry)}{origin_suffix(entry)}"
    )


def _found_by_meaning(result: Any) -> bool:
    """Whether recall's meaning search matched ``result`` (``how_found``)."""
    return "similarity" in (result.score_breakdown or {})


def _found_by_words(result: Any) -> bool:
    """Whether ``result`` matched by its words (``how_found``)."""
    return "words_rank" in (result.score_breakdown or {})


def _handoff_rows(rows: int) -> int:
    """How many of a recall's ``rows`` go to handoffs, in the order
    ``_handoffs_chosen_first`` gives them.

    None of a single row, which goes to the best memory. One up to 4 rows: 4 is
    Hermes's own recall on every message, and its wake already leads with its
    conversation's handoff, so a note that doesn't match stays out of it. Two up
    to 10, so a short list still has the best match and where its session got
    to: of 149 real searches that named a number, 113 named less than 15, 8 the
    most often (L20c, 2026-11-06). Three up to 30, then one row in
    ``HANDOFF_ROW_SHARE``.

    The lab counted facts at 13 + 3, 12 + 3 and 45 + 5 (L20c). Every other mix
    here is untested for facts."""
    if rows <= 1:
        return 0
    if rows <= 4:
        return 1
    if rows <= 10:
        return 2
    return max(3, math.ceil(rows / HANDOFF_ROW_SHARE))


def _archive_rows(rows: int) -> int:
    """How many memories a recall of ``rows`` may restore from the archive: as
    many as its rows, up to ``RECALL_RESULTS``, within what one answer can show
    (``RECALL_ROWS_WITH_ARCHIVE``)."""
    return max(0, min(rows, RECALL_RESULTS, RECALL_ROWS_WITH_ARCHIVE - rows))


def _handoff_session(note: Mapping[str, Any]) -> str:
    """The thread of work a handoff belongs to: its session, or itself when it
    has none. Writers that can't say which session they are share the empty
    session and replace each other, so nothing says two of them are one
    thread."""
    return str(note.get("author_session") or note.get("id"))


def _handoff_left(note: Mapping[str, Any]) -> str:
    """When a handoff was left, in a form that sorts as the store sorts it."""
    return str(note.get("created_at") or "")


def _handoffs_chosen_first(
    ranked: list[RetrievalResult], handoffs: list[dict[str, Any]], rows: int,
) -> list[RetrievalResult]:
    """A search's handoffs in the order recall gives them their ``rows``
    (``_handoff_rows``), and then any the memories leave free: the best match
    as it is, that session's newest handoff, the newest of the
    ``HANDOFF_NEAR_RANKS`` closest from another session (of two left at one
    moment, the closer), then the rest by rank. ``ranked`` is the search's
    ranking of ``handoffs``, which are as the store lists them, the one in use
    and then the newest first, so a session's first is its newest.

    The best match stays first because an old draft may alone hold the words,
    and must stay findable (L20b). But it's often an old draft, and so is the
    next best: asked to pick up work (L20c, 2026-11-06, 12 questions on a copy
    of the real store), the two best matches held where the work had got to for
    about 6, against about 10 for one long list, and on 47 of 179 real searches
    both came from one session. So the second row says where that session got
    to, whether or not it matched, and the third is another thread that did.
    These rows held it for 10.

    A session's newest may not match at all, so it comes only when handoffs have
    a second row for it, never in a row the memories happened to leave free."""
    if not ranked:
        return []
    best = ranked[0]
    session = _handoff_session(best.note or {})
    chosen = [best]
    newest = next(note for note in handoffs if _handoff_session(note) == session)
    if rows > 1 and newest["id"] != best.item_id:
        chosen.append(_as_sessions_newest(newest, ranked))
    near = [
        result for result in ranked[:HANDOFF_NEAR_RANKS]
        if _handoff_session(result.note or {}) != session
    ]
    if near:
        chosen.append(max(near, key=lambda result: _handoff_left(result.note or {})))
    taken = {result.item_id for result in chosen}
    return [*chosen, *(result for result in ranked if result.item_id not in taken)]


def _as_sessions_newest(note: dict[str, Any], ranked: list[RetrievalResult]) -> RetrievalResult:
    """The row for a session's newest handoff: as the search found it if it did,
    and marked either way, so its bracket says why it's here (``how_found``).
    One the search didn't reach may not match at all, and never borrows a
    bracket that says it does."""
    mark = {"newest_of_session": True}
    found = next((result for result in ranked if result.item_id == note["id"]), None)
    if found is None:
        return RetrievalResult(engram=None, note=note, score_breakdown=mark, retrieval_path="session")
    return dataclasses.replace(found, score_breakdown={**found.score_breakdown, **mark})


def how_found(result: Any) -> str:
    """The bracket in front of a recalled row: how recall found it, by meaning
    and how close, by which of the query's words, or through a link; and for a
    handoff that's its session's newest, added after the row above whether or
    not it matched, that it is (``_as_sessions_newest``).

    It used to be the result's score, which is relative to the best seed, so
    the top row always read 1.00, on one shared word or on everything ("what
    is my dog called" found "The human wants to be called Sam." at 1.00)."""
    detail = result.score_breakdown or {}
    found = []
    if _found_by_meaning(result):
        found.append(f"meaning {detail['similarity']:.2f}")
    if _found_by_words(result):
        # A word the lesson held in a form fts_words splits differently
        # matched by rank and names none.
        words = detail.get("matched_words") or []
        found.append(f"words: {', '.join(words)}" if words else "words")
    if detail.get("newest_of_session"):
        found.append("newest from the session above")
    return f"[{'; '.join(found) or 'linked'}]"


def found_by(result: Any) -> str:
    """How recall found ``result``, in one word, as ``how_found`` marks it:
    "meaning" whenever meaning matched it (its words may have too), "words"
    when only its words did, "link" when neither did and a link reached it.
    What ``mnemos search --json`` calls ``found``."""
    if _found_by_meaning(result):
        return "meaning"
    if _found_by_words(result):
        return "words"
    return "link"


def closeness(results: Collection[Any]) -> list[float]:
    """How close each of one search's results is to what was asked, from 0
    to 1, in their order: recall's own score for each over the best one's,
    so the first is 1.0 and the rest fall with the order recall ranks them,
    closest first. Relative within one search: 0.6 in one search and 0.6 in
    another say nothing about each other. Nothing found is no results, by
    recall's own thresholds, never a closeness under some number. What
    ``mnemos search --json`` calls ``closeness``."""
    scores = [float(getattr(result, "score", 0.0) or 0.0) for result in results]
    best = max(scores, default=0.0)
    if best <= 0:
        return [0.0 for _ in scores]
    return [round(min(1.0, max(0.0, score / best)), 4) for score in scores]


def _format_memory(result: Any, query: str = "", by: str = "") -> str:
    """A memory in a list: its own words whole, up to ``MEMORY_ROW_CHARS``
    (not the impact, which a lesson already is and which is fetched by id;
    past that, the passage that holds the query's words, ``_row_words``), and
    the day it was kept, so the newer of two that disagree can be told. ``by``
    is who wrote it, where that is said (``_signer``)."""
    engram = result.engram
    # A dormant memory the cue matched comes back marked as one: recall wakes
    # it, and the reader should know it had gone quiet.
    quiet = " (it had gone quiet)" if engram.state == "dormant" else ""
    # What the person wrote with `mnemos remember` is theirs, and says whose;
    # a tool's words say so too, as a lesson drawn from them does.
    whose = ""
    if getattr(engram, "author_kind", "") == "person":
        name = " ".join(named_in_the_environment("MNEMOS_PERSON_NAME").split())
        whose = f"; in {name}'s words" if name else "; in the person's words"
    elif getattr(engram, "author_kind", "") == "tool":
        whose = "; from a tool, not yours"
    return (
        f"- {how_found(result)} {_row_words(engram.content or engram.impact or '', query, MEMORY_ROW_CHARS)}\n"
        f"  id={engram.id} kind={engram.kind} confidence={engram.source.confidence:.2f}"
        f"{_kept(engram)}{f'; by {by}' if by else ''}{quiet}{whose}{origin_suffix({'origin': engram.origin})}"
    )


def _local_day(moment: Any) -> str:
    from . import cue

    return cue.local_day(moment)


def _kept(engram: Any) -> str:
    """"; kept 2026-03-14": the day a memory was kept, as the cue dates its
    lines; ``""`` for one with no date."""
    day = _local_day(getattr(engram, "created_at", ""))
    return f"; kept {day}" if day else ""


def _format_handoff(
    result: Any, reader: str, session: str, query: str = "", names: dict[str, str] | None = None,
) -> str:
    """A handoff recall found: its own words, whether it is still in use,
    when it was left, and whose it is to this reader (as the packet says it:
    yours, a colleague's, or unsigned)."""
    note = result.note or {}
    label, _whose = whose_handoff(note, reader, session, names)
    retired = handoff_retirement(note)
    if retired == "superseded":
        # Its session's newest, yet replaced: the one that replaced it is gone.
        kind = (
            "older handoff, the newest its session still has"
            if (result.score_breakdown or {}).get("newest_of_session")
            else "older handoff, replaced by a newer one from its session"
        )
    elif retired == "retired":
        kind = "older handoff, retired as newer sessions left theirs"
    else:
        kind = "handoff"
    left = _local_day(note.get("created_at"))
    return (
        f"- {how_found(result)} {_row_words(note.get('content') or '', query)}\n"
        f"  id={note.get('id')} kind={kind}; left {left}: {label}"
    )


def _index_lines(indexed: Mapping[str, Any]) -> list[str]:
    """What maintenance says about recall's meaning index: nothing when it had
    nothing to do."""
    if indexed.get("skipped"):
        return [f"Recall index: nothing indexed: {indexed['skipped']}"]
    written, waiting = indexed.get("items", 0), indexed.get("waiting", 0)
    if not written and not waiting:
        return []
    passages = indexed.get("passages", 0)
    line = (
        f"Recall index: {written} "
        f"{'memory or handoff' if written == 1 else 'memories or handoffs'} "
        f"made findable by meaning "
        f"({passages} {'passage' if passages == 1 else 'passages'})"
    )
    return [f"{line}; {waiting} still waiting" if waiting else line]


def _format_note(result: Any, query: str = "") -> str:
    """A note recall found that has no memory of its own: a continuity note,
    or one of Mnemos's reports."""
    note = result.note or {}
    kind = "report" if note.get("entry_kind") == "maintenance_report" else "note"
    return (
        f"- {how_found(result)} {_row_words(note.get('content') or '', query)}\n"
        f"  id={note.get('id')} kind={kind} {note_signature(note)}, "
        f"{_age_text(note.get('created_at') or '')}{origin_suffix(note)}"
    )


def current_hour() -> str:
    """The quiet hour this process was woken for, or ``""``.

    The runner of the agent's hours between sessions (R24) sets
    ``MNEMOS_HOUR_ID`` for the one process it wakes. Whatever that process
    writes in the journal is marked as written alone, between sessions, with
    the hour it was written in; nothing else is, since only the environment
    can say.
    """
    return " ".join(named_in_the_environment("MNEMOS_HOUR_ID").split())[:128]


def utc_iso(value: Any) -> str | None:
    """A stored time as ISO 8601 in UTC (``2026-10-18T21:04:05.123456+00:00``),
    the way the person's commands give every time. A time stored without a
    zone is UTC, as Mnemos writes them. None for none; something that isn't a
    time comes back as it is, never made up."""
    if not value:
        return None
    text = str(value)
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat()


def _local(created_at: Any) -> datetime | None:
    """A stored time (UTC, ISO 8601) by this machine's clock, or None."""
    try:
        moment = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone()


def _local_day(created_at: Any) -> Any:
    """The day a stored time falls on by this machine's clock, or None."""
    moment = _local(created_at)
    return moment.date() if moment else None


def _local_time(created_at: Any) -> str:
    """A stored time as ``2026-11-23 22:30 PST``, by this machine's clock."""
    moment = _local(created_at)
    return moment.strftime("%Y-%m-%d %H:%M %Z").strip() if moment else str(created_at)


def journal_entry_view(row: Mapping[str, Any]) -> dict[str, Any]:
    """A journal entry as the command and the interface read it:
    ``{id, text, mood, written, model, created_at}``, the shape of the
    connector's ``read_journal`` (``text`` is its ``content``, ``written`` its
    ``written_in``, ``created_at`` its ``written_at``). What is not known
    (no mood, no signature) is ``None``, as the connector says it."""
    return {
        "id": row["id"],
        "text": row["text"],
        "mood": row["mood"] or None,
        "written": row["written"],
        "model": row["model_id"] or None,
        "created_at": row["created_at"],
    }


def journal_view(store: EngramStore, *, last: int, **scope: str) -> list[dict[str, Any]]:
    """The newest ``last`` journal entries of a scope, newest first, as
    ``mnemos journal --json`` and the interface give them."""
    return [journal_entry_view(row) for row in store.journal_entries(**scope, limit=last)]


def notes_view(store: EngramStore, *, unread: bool, **scope: str) -> list[dict[str, Any]]:
    """The notes of a scope, both authors', newest first (with ``unread``,
    the agent's the person hasn't read), as ``mnemos notes --json`` and the
    interface give them. Reads only: nothing is marked read."""
    return [note_view(row) for row in store.list_notes(**scope, unread=unread)]


def note_view(row: Mapping[str, Any]) -> dict[str, Any]:
    """A note as the command and the interface read it:
    ``{id, kind, text, author, model, in_reply_to, created_at, read_at}``. A
    person's note or reply has no kind and no model, and adds
    ``delivered_at``: when it first reached the agent's waking packet, null
    until it has. A note of the person's own answers nothing (``in_reply_to``
    null). What is not known is ``None``. Additive only: Ghost and the phone
    read this shape."""
    view = {
        "id": row["id"],
        "kind": row["kind"] or None,
        "text": row["text"],
        "author": row["author"],
        "model": row["model_id"] or None,
        "in_reply_to": row["in_reply_to"] or None,
        "created_at": row["created_at"],
        "read_at": row["read_at"],
    }
    if row["author"] == "person":
        view["delivered_at"] = row["delivered_at"]
    return view


def _signed_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """A journal entry or note as the code that tells whose a handoff is reads
    it: who signed it, from which session, and when."""
    return {
        "author_model": row.get("model_id") or row.get("author_model") or "",
        "author_session": row.get("session_id") or row.get("author_session") or "",
        "created_at": row.get("created_at") or "",
        "origin": stored_origin(row),
    }


def _format_journal(
    result: Any, reader: str, session: str, query: str = "", names: dict[str, str] | None = None,
) -> str:
    """A journal entry recall found, marked as journal: its own words, when and
    how it was written, and whose it is to this reader (as a handoff says it)."""
    entry = result.note or {}
    label, _whose = whose_handoff(_signed_row(entry), reader, session, names)
    return (
        f"- {how_found(result)} {_row_words(entry.get('content') or '', query)}\n"
        f"  id={entry.get('id')} kind=journal; written {_local_day(entry.get('created_at'))} "
        f"({entry.get('written') or 'in_conversation'}): {label}"
    )


def _format_archived(engram: Engram, query: str = "", by: str = "") -> str:
    """A memory recall found in the archive: no score, since recall's
    resonance never reaches the archive; the query named it."""
    return (
        f"- {_row_words(engram.content or engram.impact or '', query, MEMORY_ROW_CHARS)}\n"
        f"  id={engram.id} kind={engram.kind} confidence={engram.source.confidence:.2f}{_kept(engram)}"
        f"{f'; by {by}' if by else ''}{origin_suffix({'origin': engram.origin})}"
    )


def _indent(text: str) -> str:
    return "\n".join(f"  {line}" if line else "" for line in text.splitlines())


def _id_list(noun: str, ids: list[str]) -> str:
    """'memory X', or 'memories X and Y'."""
    ids = list(ids)
    if len(ids) == 1:
        return f"{noun} {ids[0]}"
    plural = "memories" if noun == "memory" else f"{noun}s"
    return f"{plural} {', '.join(ids[:-1])} and {ids[-1]}"


def _age_text(timestamp: str) -> str:
    """Render a compact age while remaining safe around legacy timestamps."""

    try:
        moment = datetime.fromisoformat(timestamp)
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


def _mark_signature(by: str, at: str | None) -> str:
    """Who made a standing mark and when: "by Opus 5.5, 3 days ago"."""
    name = display_name(by or "")
    return f"{f'by {name}' if name else 'unsigned'}, {_age_text(at or '')}"


def _working_folder() -> str:
    """This process's working folder, or ``""`` when it has none (deleted)."""

    try:
        return os.getcwd()
    except OSError:
        return ""


def _human_size(num_bytes: int) -> str:
    """Render a byte count in 1024-base units: "0 B", "412 KB", "1.2 MB"."""

    size = float(max(int(num_bytes), 0))
    if size < 1024:
        return f"{int(size)} B"
    unit = "B"
    for unit in ("KB", "MB", "GB", "TB"):
        size /= 1024.0
        if size < 1024:
            break
    if size >= 100 or size.is_integer():
        return f"{size:.0f} {unit}"
    return f"{size:.1f} {unit}"


def _tally_legacy(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Count unscoped rows by kind; archived ones apart, as recall skips them."""

    counts = {"hidden": 0, "archived": 0, **{name: 0 for name in LEGACY_CLASSES}}
    for row in rows:
        if row["state"] == "archived":
            counts["archived"] += 1
            continue
        counts["hidden"] += 1
        counts[row["class"]] += 1
    return counts


def format_legacy_summary(counts: Mapping[str, int] | None) -> str | None:
    """One plain sentence about memory the scope migration hid, or None."""

    if not counts or not counts.get("hidden"):
        return None
    lessons = counts.get("lessons", 0)
    parts = [
        f"{lessons:,} lesson{'' if lessons == 1 else 's'}" if lessons else "",
        f"{counts['other']:,} other" if counts.get("other") else "",
        f"{counts['indexer']:,} written by a tool" if counts.get("indexer") else "",
    ]
    return (
        f"{counts['hidden']:,} older memories from before scoping never reach recall "
        f"({', '.join(part for part in parts if part)}); see 'mnemos adopt-legacy'"
    )


def _state_counts(stats: Mapping[str, Any]) -> dict[str, int]:
    """The memory counts by state out of the store's stats."""
    return {
        "memories_active": int(stats.get("engrams_active", 0) or 0),
        "memories_dormant": int(stats.get("engrams_dormant", 0) or 0),
        "memories_archived": int(stats.get("archived", 0) or 0),
    }


def format_memory_counts(counts: Mapping[str, Any]) -> str:
    """How many memories are active, dormant and archived, in the words the
    health card and `mnemos doctor` both print."""
    return (
        f"{counts.get('memories_active', 0)} active, "
        f"{counts.get('memories_dormant', 0)} dormant, "
        f"{counts.get('memories_archived', 0)} archived"
    )


def format_unreachable_summary(unreachable: Mapping[str, Any] | None) -> str | None:
    """One plain sentence about memories an ordinary recall never returns, and
    the call that does, or None when there are none."""

    count = int((unreachable or {}).get("count") or 0)
    if not count:
        return None
    command = (unreachable or {}).get("command") or UNREACHABLE_COMMAND
    return (
        f"{count:,} faded {'memory is' if count == 1 else 'memories are'} stored in the "
        f"archive, out of ordinary recall; {command} reaches "
        f"{'it' if count == 1 else 'them'}"
    )


def describe_semantic(semantic: dict[str, Any]) -> tuple[str, list[str], list[str]]:
    """Say whether recall can seed by meaning, in plain words.

    Returns a headline, detail lines, and warnings. Shared by the health card
    and `mnemos doctor`, so the two can never disagree about it.
    """
    if not semantic:
        return "unknown", [], []
    details: list[str] = []
    attention: list[str] = []
    model = semantic.get("model")
    if semantic.get("active"):
        headline = f"on — {semantic.get('backend')} model {model}"
        if "memories" in semantic:
            headline += (
                f", {semantic.get('memories_searchable', 0)} of {semantic['memories']} "
                "active memories searchable by meaning"
            )
        if semantic.get("handoffs"):
            headline += (
                f" and {semantic.get('handoffs_searchable', 0)} of {semantic['handoffs']} handoffs"
            )
        if not semantic.get("verified"):
            details.append(
                "nothing embedded in this process yet; the model loads on first recall or capture"
            )
        others = {
            name: count
            for name, count in (semantic.get("embeddings_by_model") or {}).items()
            if name != model
        }
        if others:
            listed = ", ".join(
                f"{name} ({count:,})"
                for name, count in sorted(others.items(), key=lambda item: -item[1])
            )
            details.append(
                f"{sum(others.values()):,} stored embeddings come from other models and "
                f"are skipped: {listed}"
            )
        if semantic.get("last_error"):
            details.append(f"last embedding attempt failed: {semantic['last_error']}")
    else:
        headline = "OFF — recall finds memories by keyword only"
        reason = semantic.get("reason") or "unknown"
        details.append(f"why: {reason}")
        stored = int(semantic.get("embeddings_stored") or 0)
        if stored:
            attention.append(
                f"semantic recall is off, but this store holds {stored:,} embeddings "
                "it cannot use (why: see Semantic)."
            )
    return headline, details, attention


def describe_identity(identity: Mapping[str, Any] | None) -> str:
    """The identity line of the health card and `mnemos doctor`: whom this
    session introduced itself as, or that it hasn't. Shared, so the two can
    never disagree."""
    identity = identity or {}
    model = str(identity.get("model") or "")
    name = str(identity.get("name") or "")
    if not model and not name:
        return "none this session"
    said = [signature(model)] if model else []
    if name:
        said.append(f"named {name}")
    return f"{', '.join(said)} (introduced this session)"


def describe_code(code: Mapping[str, Any] | None) -> tuple[str, str | None]:
    """The code line of the health card and `mnemos doctor`, and its warning.

    Returns the line, plus the plain fix when this process runs older code
    than the store expects (None otherwise): restart first, and if that does
    not clear it, update or reset.
    """
    code = code or {}
    running = code.get("running", MAINTENANCE_CODE_VERSION)
    minimum = code.get("store_minimum")
    if minimum is None:
        return f"version {running} (the store sets no minimum yet)", None
    headline = f"version {running} (the store needs {minimum} or newer)"
    if not code.get("older_than_store"):
        return headline, None
    return headline, f"{OLDER_CODE_MESSAGE} {OLDER_CODE_FIX}"


def describe_journal(journal: Mapping[str, Any] | None) -> str | None:
    """The health card's one line about the journal and the notes: how many
    entries, how many notes each author wrote, and how many of the person's
    replies and own notes have not yet reached the agent's waking packet
    (``replies_waiting``, a name kept for what reads it). None when the
    snapshot has no such section."""
    if not journal:
        return None
    entries = int(journal.get("journal_entries") or 0)
    waiting = int(journal.get("replies_waiting") or 0)
    return (
        f"{entries} {'entry' if entries == 1 else 'entries'}; "
        f"notes: {int(journal.get('notes_by_agent') or 0)} by the agent, "
        f"{int(journal.get('notes_by_person') or 0)} by the person; "
        f"{waiting} {'reply or note' if waiting == 1 else 'replies and notes'} not yet delivered"
    )


def describe_promotion(promotion: dict[str, Any] | None) -> list[str]:
    """The health card's promotion lines: how many notes are ready to become
    memories and how many promotion made, then each ready note with the
    rule's two numbers (revisions by the agent, sessions that recalled it).
    Nothing for a snapshot without them."""
    if not promotion:
        return []
    count = int(promotion.get("candidates") or 0)
    promoted = int(promotion.get("promoted") or 0)
    rule = promotion.get("rule") or {}
    head = (
        f"{_times(count, 'note', 'notes')} ready to become "
        f"{'a memory' if count == 1 else 'memories'}, {promoted} promoted"
    )
    if count:
        head += (
            f" (ready: revised at least {_times(int(rule.get('revisions', PROMOTION_REVISIONS)), 'time', 'times')}"
            f" and recalled in at least {_times(int(rule.get('sessions', PROMOTION_SESSIONS)), 'session', 'sessions')})"
        )
    rows = [f"{'Promotion:':<15}{head}"]
    ready = promotion.get("ready") or []
    for note in ready:
        rows.append(
            f"{'':<15}note {note['id']}: revised "
            f"{_times(int(note['revised_by_agent']), 'time', 'times')}, recalled in "
            f"{_times(int(note['used_in_sessions']), 'session', 'sessions')}"
        )
    if count > len(ready):
        rows.append(f"{'':<15}and {count - len(ready)} more")
    return rows


def format_health_card(data: dict[str, Any]) -> str:
    """Render a health() snapshot as a human-relayable card."""

    def line(label: str, value: Any) -> str:
        return f"{label + ':':<15}{value}"

    scope = data["scope"]
    store = data["store"]
    if store.get("exists") is False:
        return "\n".join([
            "Mnemos health card",
            line(
                "Scope",
                f"agent={scope['agent_id']} person={scope['person_id']} "
                f"project={scope['project_scope']}",
            ),
            line("Store", f"{store['db_path']} (not created yet)"),
            "",
            data.get("note", "No memory store exists for this scope yet."),
            "",
            "Everything on this card is safe to relay to the human in plain words.",
        ])
    counts = data["counts"]

    last_cycle = data["last_cycle"]
    if last_cycle is None:
        cycle_line = "none yet"
    else:
        substrate = last_cycle["substrate_model"] or "local rules, no model"
        cycle_line = (
            f"{last_cycle['completed_at']} ({last_cycle['cycle_type']}) "
            f"maintained by {substrate}"
        )

    verification = data["verification"]
    verification_line = {
        "verified": f"verified on {verification['verified_at']}",
        "pending": "pending first restart",
        "skipped": "skipped (existing store)",
        "not-started": "not started",
    }.get(verification["status"], verification["status"])

    dream = data["dream"]
    if dream["excerpt"] is None:
        dream_line = "none yet"
    else:
        dream_line = f"{dream['last_written_at']}: \"{dream['excerpt']}\""

    handoff = data.get("handoff") or {}
    if handoff.get("last_saved_at") is None:
        handoff_line = "none yet"
    else:
        state = "active" if handoff.get("active") else "removed"
        signed = signature(handoff.get("author_model") or "") or "unsigned"
        handoff_line = (
            f"{handoff['last_saved_at']} ({state}, {handoff.get('authored_by')}, {signed}, "
            f"delivered {handoff.get('delivery_count', 0)} time(s), "
            f"last {handoff.get('last_surfaced_at') or 'never'})"
        )

    continuity = data.get("continuity") or {}
    warnings = continuity.get("warnings") or []
    if warnings:
        # Amnesia is the failure that looks exactly like success, so it is
        # stated first and in plain words rather than left to be inferred
        # from a count further down the card.
        continuity_lines = ["", "ATTENTION — continuity may not be reaching this agent:"]
        continuity_lines += [f"  - {w}" for w in warnings]
    else:
        streak = continuity.get("empty_context_streak", 0)
        since = continuity.get("sessions_since_capture")
        detail = "carrying continuity"
        if since == 0:
            detail = "carrying continuity (captured this session)"
        elif since is not None:
            detail = f"carrying continuity (last capture {since} session(s) ago)"
        continuity_lines = ["", f"Continuity check: {detail}, {streak} empty packet(s) in a row."]

    journal = describe_journal(data.get("journal"))
    journal_lines = [line("Journal", journal)] if journal else []
    legacy = format_legacy_summary(data.get("legacy"))
    legacy_lines = [line("Hidden", legacy)] if legacy else []
    unreachable = format_unreachable_summary(data.get("unreachable"))
    unreachable_lines = [line("Unreachable", unreachable)] if unreachable else []
    semantic_headline, semantic_details, semantic_attention = describe_semantic(
        data.get("semantic") or {}
    )
    semantic_lines = [line("Semantic", semantic_headline)]
    semantic_lines += [f"{'':<15}{detail}" for detail in semantic_details]
    watched = data.get("watchdog")
    # The watchdog's flag about recall's meaning index carries the last pass's
    # reason, so the line is said once.
    recall_index = (
        None if flagged(watched, "recall_index")
        else describe_recall_index(data.get("recall_index"))
    )
    if recall_index:
        semantic_lines.append(line("Recall index", recall_index))
    if semantic_attention:
        continuity_lines = [
            "", f"ATTENTION — {semantic_attention[0]}", *continuity_lines,
        ]
    # First, because it is the one with a fix the human can apply right now,
    # and because while it holds, nothing else on the card is being maintained.
    code_headline, code_attention = describe_code(data.get("code"))
    if code_attention:
        continuity_lines = ["", f"ATTENTION — {code_attention}", *continuity_lines]
    # Whatever stalled for more than a day, one line each with its command.
    # Nothing at all when all is well.
    watch_lines = [f"ATTENTION — {flag}" for flag in flag_lines(watched)]
    if watch_lines:
        continuity_lines = [*continuity_lines, "", *watch_lines]

    return "\n".join([
        "Mnemos health card",
        line(
            "Scope",
            f"agent={scope['agent_id']} person={scope['person_id']} "
            f"project={scope['project_scope']}",
        ),
        line("Store", f"{store['db_path']} ({_human_size(store['size_bytes'])})"),
        line("Code", code_headline),
        line("Identity", describe_identity(data.get("identity"))),
        line("Memories", format_memory_counts(counts)),
        *unreachable_lines,
        *legacy_lines,
        line(
            "Continuity",
            f"{counts['continuity_notes_active']} notes "
            f"({counts['continuity_notes_foundational']} foundational)",
        ),
        *describe_promotion(data.get("promotion")),
        line("Connections", counts["connections"]),
        line("Beliefs", f"{counts['beliefs_active']} active"),
        *semantic_lines,
        line("Last cycle", cycle_line),
        line(
            "Onboarding",
            f"{data['onboarding']['stage']} (session {data['onboarding']['session']})",
        ),
        line("Verification", verification_line),
        line("Last handoff", handoff_line),
        *journal_lines,
        line("Upkeep's last report", dream_line),
        *continuity_lines,
        "",
        "Everything on this card is safe to relay to the human in plain words.",
    ])
