"""
Embedding index for semantic similarity search.

Supports two backends:
  1. Local sentence-transformers (all-MiniLM-L6-v2, 384 dims) — the default:
     it embeds on this machine, and nothing leaves it
  2. Gemini API (gemini-embedding-2-preview, 3072 dims) — only when the person
     chooses it for Mnemos: it is sent the words of every memory and question
     it embeds

Backend selection (``embedding_choice``, one answer for every index and for
`mnemos doctor`):
  - Gemini when MNEMOS_EMBEDDING_PROVIDER=gemini (the environment, or a .env
    file Mnemos reads) or ``embeddings.provider`` in its config chooses it,
    and a GEMINI_API_KEY is found. A key on its own chooses nothing
  - Otherwise local sentence-transformers: nothing chosen, local chosen,
    Gemini chosen with no key, or a provider Mnemos doesn't know
  - If the local model can't run here, all operations return empty results,
    and status() says why — recall then seeds from keywords alone, which must
    never happen without anyone being told

Embeddings stored in SQLite alongside engrams. A vector is only ever
compared with vectors from the same model.

The local model loads from the files already on this machine and nowhere else
(``local_files_only``). Loading it used to ask the Hugging Face Hub about it
first: on 2026-09-26 `mnemos doctor` sat over two minutes in an SSL read while
loading a model that was already cached, and every session's first meaning
search makes the same load. Nor does a load reach the network another way:
the Hub libraries are offline while it runs (``_hub_offline``). Downloading
is one explicit step, ``mnemos embeddings download`` (``download_local_model``).

A process rarely loads it at all: one small process holds it for the whole
machine, and every session's server asks that one (``mnemos.shared_model``).
A process loads its own only when there is none to ask.

Recall's meaning index is ``passage_vectors``: each memory recall can return,
and each handoff, cut into passages (``passages``) with a vector for each, and
found by its best one. The model reads about 256 tokens, so one vector of a
long text says nothing about its second half; and it is trained on sentence
pairs and averages what it reads, so one vector of several ideas is a blur of
them. So a text is read twice over: in windows of a few sentences, and as a
whole (its first 700 characters). A memory whose impact holds a lesson the
agent wrote has that lesson as one more passage (``LESSON_PART``): it is found
by what it taught as well as by what happened. ``embeddings`` keeps one vector
per memory's whole text, as capture writes it, for recall until a memory has
passages. Maintenance links by the passages alone (``search_candidates`` with
``passages_only``), as recall scores them.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import struct
import threading
import time
import urllib.request
import urllib.error
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..shared_model import NotReady, NotShared, SharedModel, join as join_shared_copy

log = logging.getLogger(__name__)

# Recall's meaning index (schema v15, and created here too for an index opened
# on a database no store has migrated). One row per passage of a memory or a
# handoff; ``text_hash`` is the text the passages were cut from, so a text that
# changed is cut and embedded again, and ``scheme`` is how it was cut
# (``PASSAGE_SCHEME``), so a text cut an older way is cut again. Rebuildable
# from the words at any time; it is never memory itself.
PASSAGE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS passage_vectors (
    item_id TEXT NOT NULL,
    model_name TEXT NOT NULL,
    part INTEGER NOT NULL,
    text_hash TEXT NOT NULL,
    dims INTEGER NOT NULL,
    embedding BLOB NOT NULL,
    scheme INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (item_id, model_name, part)
)
"""

# How the passages of a text are cut (``passages``), which every row records:
#   1  passages of up to 700 characters at paragraph, sentence and word breaks
#      (R08). A row written by code that names no scheme was cut this way.
#   2  windows of whole sentences, about 300 characters, each overlapping the
#      next by one sentence; and the text's first 700 characters, whole.
#   3  the same, and a memory's lesson (the impact the agent wrote, when its
#      words don't already say it) as one more passage, part ``LESSON_PART``.
# A row cut by an older scheme is stale: its item waits to be indexed again and
# is never found by it. On a copy of the live store, a standing rule of 548
# characters was one scheme-1 passage, which scored 0.24 against "plain
# language, brief replies, no jargon", under the floor (0.3 then); the window
# of its first three sentences scores 0.52, above anything else the query
# meets. Under scheme 2, on a copy of the live store, 29 of the 172 active
# memories with a lesson of the agent's had no lesson memory holding the same
# words; asked with each lesson's first sentence, recall's top ten held 15 of
# them, and under scheme 3 all 29.
# A newer scheme's rows count here, and this code never cuts them again. The
# text's own passages keep the hash of the text alone, as scheme 2 wrote it,
# so code on scheme 2 reads scheme-3 rows as current and never cuts them back.
PASSAGE_SCHEME = 3
# The part number of a memory's lesson passage: far above any text's own
# passages (0 to PASSAGE_LIMIT - 1). Its row's text_hash is the lesson's.
LESSON_PART = 1000
_FIRST_SCHEME = 1
_SCHEME_COLUMN = f"scheme INTEGER NOT NULL DEFAULT {_FIRST_SCHEME}"
# A window: whole sentences, together at most this long. A sentence longer
# than this alone is cut at spaces into near-equal pieces.
WINDOW_CHARS = 300
# The whole-text passage: a text's first this-many characters, about 150 to
# 200 of the model's 256 tokens.
PASSAGE_CHARS = 700
# Passages kept for one text: enough for its first ~16,000 characters however
# its sentences run. Windows advance least with sentences of about 100
# characters (two to a window, one shared), about 101 characters each: 159
# windows and the whole. A capture can run to 65,536; past this, the rest is
# found by its words.
PASSAGE_LIMIT = 160
# λ, the length penalty of an item's meaning score (``search_candidates``):
# its best passage's similarity less λ · ln(its passages). An item counts by
# its best passage, so a long text has more chances: a handoff of 16,000
# characters has up to 160, a short memory one. The penalty orders, and only
# that: a floor (recall's, the cue's gate) reads the best similarity itself,
# so a long item is ranked lower but never pushed under a floor. Chosen from
# 0, 0.01, 0.02 and 0.03 on copies (WP-R08c): at 0.02 the plain-words rule
# rose from 23rd to 17th for "how should I write my replies to Riley", the
# lab's 29 facts were unchanged, and the cue kept its 20 lines that bore on
# the lab's prompts (two of them, in one task, traded for two others that
# did too).
LENGTH_PENALTY = 0.02

# The write path (a capture, a correction, a handoff) never waits long on
# indexing. Each pass it makes may spend about this many seconds on embedding
# calls, all of them before one deadline, however they are batched; what does
# not finish waits for the scheduled `mnemos consolidate` or
# `mnemos embeddings index`. With a slow provider a handoff used to wait 120 s
# for the batch and then 30 s for each passage: about 14 minutes for 24. The
# local model's one-time load (from this machine only, once per process) is
# not an embedding call and is not counted.
WRITE_EMBED_SECONDS = 2.0
# A local model can't be stopped mid-batch, so impact lines are embedded this
# many at a time, and no batch starts after the write path's deadline.
_IMPACT_BATCH = 32
# A network backend's wait for one call, anywhere: recall's and the cue's
# query, doctor's probe, the maintenance cycle's link lookups, and every
# indexing request. Outside the write path the Gemini backend waited 30 s for
# one text and 120 s for a batch, so a network that hung held recall, doctor,
# and every capture whose maintenance looked up links (up to 50 lookups of
# 30 s each). A call that times out gives nothing and is not retried: the step
# that wanted meaning goes on by words, and the backend counts it
# (``EmbeddingIndex.timeouts``) for the watchdog.
NETWORK_TIMEOUT = 2.0
# The same wait on the write path, and never past the pass's deadline. No
# retry, and no second try one passage at a time: a failure leaves the items
# waiting.
WRITE_NETWORK_TIMEOUT = NETWORK_TIMEOUT
# Passages embedded per call on the write path, so the time budget can stop
# between calls (a local call of this size takes well under a tenth of a second).
_WRITE_CHUNK = 16
# Texts in one request to a network backend, so a request fits in its
# NETWORK_TIMEOUT: the write path's chunk. Outside it, one request carried up
# to 100 and had 120 s.
NETWORK_CHUNK = _WRITE_CHUNK

# Where a sentence ends: a run of . ! ? or …, and any closing quotes or
# brackets after it, before a space. A line break ends one too.
_SENTENCE_END = re.compile("[.!?…]+[\"'”’)\\]]*(?=\\s)")
# Words whose last period ends no sentence.
_ABBREVIATIONS = frozenset({"e.g", "i.e", "etc", "vs", "cf"})

# Failures already logged in this process. Each is said once, not on every
# capture and recall that runs into it.
_LOGGED: set[str] = set()


def _log_once(key: str, level: int, message: str, *args: Any) -> None:
    if key in _LOGGED:
        return
    _LOGGED.add(key)
    log.log(level, message, *args)


def _clip(text: str, limit: int = 600) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def text_hash(text: str) -> str:
    """Which text a set of passages was cut from."""
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()[:16]


def _lesson_hash(lesson: str | None) -> str | None:
    """Which lesson a lesson passage was cut from; None for no lesson."""
    return text_hash(lesson) if (lesson or "").strip() else None


def passages(text: str) -> list[str]:
    """``text`` as recall's meaning index reads it (scheme 2): first the whole
    text, as far as its first ``PASSAGE_CHARS`` characters; then windows of
    whole sentences, each at most ``WINDOW_CHARS`` long and beginning with the
    sentence the one before it ended with, when the two fit in one window. A
    text that is one window is one passage. At most ``PASSAGE_LIMIT`` in all.

    An item is found by its best passage, so a question can meet a text's gist
    or one of its sentences: a window holds one idea or a few, which the model
    can read without blurring them into the rest."""
    whole = " ".join((text or "").split())
    if not whole:
        return []
    windows = _windows([piece for sentence in _sentences(text) for piece in _pieces(sentence)])
    if len(whole) > PASSAGE_CHARS:
        cut = whole.rfind(" ", 0, PASSAGE_CHARS + 1)
        whole = whole[:cut if cut > 0 else PASSAGE_CHARS]
    if windows == [whole]:
        return windows
    return [whole, *windows][:PASSAGE_LIMIT]


def passages_cut_short(text: str) -> bool:
    """Whether ``passages`` leaves some of ``text`` without a passage: it would
    have more than ``PASSAGE_LIMIT``, and the rest is found by its words only."""
    whole = " ".join((text or "").split())
    if not whole:
        return False
    windows = _windows([piece for sentence in _sentences(text) for piece in _pieces(sentence)])
    return 1 + len(windows) > PASSAGE_LIMIT


def lesson_passage(lesson: str) -> str:
    """A memory's lesson as one passage: on one line, its first
    ``PASSAGE_CHARS`` characters, like a text's whole-text passage."""
    whole = " ".join((lesson or "").split())
    if len(whole) > PASSAGE_CHARS:
        cut = whole.rfind(" ", 0, PASSAGE_CHARS + 1)
        whole = whole[:cut if cut > 0 else PASSAGE_CHARS]
    return whole


def _sentences(text: str) -> list[str]:
    """``text``'s sentences, in order, each on one line with single spaces.
    A line break ends a sentence, and so does ``_SENTENCE_END``, except the
    period of an abbreviation or of a list's number ("1.")."""
    found: list[str] = []
    for line in (text or "").splitlines():
        line = " ".join(line.split())
        start = 0
        for end in _SENTENCE_END.finditer(line):
            if end.group() == ".":
                word = line[:end.start()].rsplit(" ", 1)[-1].lstrip("([{\"'“‘").lower()
                if word in _ABBREVIATIONS or line[start:end.start()].strip().isdigit():
                    continue
            if line[start:end.end()].strip():
                found.append(line[start:end.end()].strip())
            start = end.end()
        if line[start:].strip():
            found.append(line[start:].strip())
    return found


def _pieces(sentence: str) -> list[str]:
    """``sentence`` whole, or, when it alone is longer than a window, cut at
    spaces into the fewest pieces that fit, as near equal as the spaces allow
    (a word longer than a window is cut where it must be)."""
    pieces: list[str] = []
    while len(sentence) > WINDOW_CHARS:
        count = -(-len(sentence) // WINDOW_CHARS)
        cut = sentence.rfind(" ", 0, -(-len(sentence) // count) + 1)
        if cut <= 0:
            cut = sentence.rfind(" ", 0, WINDOW_CHARS + 1)
        if cut <= 0:
            cut = WINDOW_CHARS
        pieces.append(sentence[:cut].strip())
        sentence = sentence[cut:].strip()
    if sentence:
        pieces.append(sentence)
    return pieces


def _windows(sentences: list[str]) -> list[str]:
    """``sentences`` packed in order into windows of at most ``WINDOW_CHARS``,
    each window beginning with the last sentence of the one before when that
    sentence and the next fit in one window (otherwise it could only repeat)."""
    windows: list[str] = []
    first, count = 0, len(sentences)
    while first < count:
        end, length = first + 1, len(sentences[first])
        while end < count and length + 1 + len(sentences[end]) <= WINDOW_CHARS:
            length += 1 + len(sentences[end])
            end += 1
        windows.append(" ".join(sentences[first:end]))
        if end >= count:
            break
        shared = end - 1
        overlaps = shared > first and len(sentences[shared]) + 1 + len(sentences[end]) <= WINDOW_CHARS
        first = shared if overlaps else end
    return windows


def _describe_failure(exc: BaseException) -> str:
    """Name what actually failed, in one line.

    Libraries wrap the real error. transformers turns any failure while
    loading a model class into "Could not import module 'X'", twice over, so
    the message that says what to fix sits at the bottom of the chain. On
    2026-09-24 that bottom was a stray profile.py shadowing the standard
    library, reported as a torch/transformers incompatibility because only
    the top was visible. Lead with the root cause; keep the top for
    recognition.
    """
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and all(current is not seen for seen in chain) and len(chain) < 8:
        chain.append(current)
        current = current.__cause__ or current.__context__

    def one(error: BaseException) -> str:
        text = " ".join(str(error).split())
        return f"{type(error).__name__}: {text}" if text else type(error).__name__

    described = one(chain[-1])
    if len(chain) > 1:
        described += f" (surfaced as {one(chain[0])})"
    return _clip(described)


# --- Key resolution (shared with mnemos/llm.py) ---

def _load_env_key(key_name: str) -> str | None:
    """Load a key from the environment or the configured .env locations.

    Delegates to llm._load_env_key so the search path (MNEMOS_ENV_PATHS,
    then cwd/.env and ~/.mnemos/.env) and MNEMOS_DISABLE_DOTENV are
    honored in one place.
    """
    from ..llm import _load_env_key as _shared_load_env_key

    return _shared_load_env_key(key_name) or None


# --- Which provider meaning search uses ---

# The providers meaning search knows. The local model embeds on this machine;
# Gemini, Google's API, is sent the words of every memory and question it
# embeds. Local is the default.
LOCAL = "local"
GEMINI = "gemini"
EMBEDDING_PROVIDERS = (LOCAL, GEMINI)
# What chooses, in the environment or a .env file Mnemos reads.
PROVIDER_SETTING = "MNEMOS_EMBEDDING_PROVIDER"
# The model each provider embeds with, unless an index is given another.
LOCAL_MODEL = "all-MiniLM-L6-v2"
GEMINI_MODEL = "gemini-embedding-2-preview"


def embedding_choice(
    provider: str | None = None, *, gemini_api_key: str | None = None,
) -> dict[str, str]:
    """Which provider meaning search uses, with which model, and why: the one
    answer for every index (``EmbeddingIndex``) and for `mnemos doctor`.

    Only a choice made for Mnemos counts, as for its model
    (``llm.chosen_provider``): ``provider`` when code passes one (None or
    blank passes none), else MNEMOS_EMBEDDING_PROVIDER, in the environment or
    a .env file Mnemos reads, else ``embeddings.provider`` in its config.
    Nothing chosen is local. A
    provider Mnemos doesn't know is said once, in the log, and is local; so
    is Gemini chosen with no GEMINI_API_KEY (``gemini_api_key`` when code
    passes one): never off, and never another service.

    A key on its own chooses nothing. Until 2026-10-19 a GEMINI_API_KEY in the
    environment, the working folder's .env or ~/.mnemos/.env was enough for
    the words of every memory and question to go to Google, with no Mnemos
    setting at all. People keep that key for other tools, and a mind that runs
    in a home folder with one in ~/.env sent its memory out.

    Returns ``provider`` (what meaning uses: "local" or "gemini") and its
    ``model``; ``chosen``, what was asked for ("" for nothing), and
    ``chosen_in``, where ("code", "the environment", a .env file's path, or
    "config"); and ``key_in``, where a GEMINI_API_KEY is ("code", "the
    environment", a .env file's path, or "" for nowhere). Reads, never writes.
    """
    from ..llm import _find_env_key

    if provider is not None and provider.strip():
        chosen, chosen_in = provider, "code"
    else:
        chosen, chosen_in = _find_env_key(PROVIDER_SETTING)
        if not chosen:
            chosen, chosen_in = _configured_provider(), "config"
    chosen = chosen.strip().lower()
    if not chosen:
        chosen_in = ""
    elif chosen not in EMBEDDING_PROVIDERS:
        _log_once(
            f"embedding-provider:{chosen}", logging.WARNING,
            "Mnemos's embedding provider %r is not one it knows (local or gemini); "
            "meaning search uses the local model, on this machine.", chosen,
        )
    key_in = "code" if gemini_api_key else _find_env_key("GEMINI_API_KEY")[1]
    if chosen == GEMINI and key_in:
        # Inside a host, from the host, for the profile speaking. Outside one,
        # from the environment and no file, as it always was.
        from ..simple_scope import named_in_the_environment

        used, model = GEMINI, named_in_the_environment("MNEMOS_EMBEDDING_MODEL") or GEMINI_MODEL
    else:
        used, model = LOCAL, LOCAL_MODEL
    return {
        "provider": used,
        "model": model,
        "chosen": chosen,
        "chosen_in": chosen_in,
        "key_in": key_in,
    }


def _configured_provider() -> str:
    """``embeddings.provider`` in Mnemos's config, or "" when it has none.

    Inside a host (Hermes), the file's choice alone, as for the model
    (``llm.chosen_provider``). The environment there is the gateway's, set for
    the profile it was started for, and it overrides the file
    (MNEMOS_EMBEDDINGS_PROVIDER reads as this setting): a profile that chose
    nothing, with a Gemini key of its own for something else, had its memory's
    words sent to Google on that other profile's choice."""
    try:
        from ..config.loader import load_config
        from ..llm import host_secrets_active

        embeddings = load_config(env_prefix=None if host_secrets_active() else "MNEMOS_").get("embeddings")
    except Exception:
        return ""
    if isinstance(embeddings, dict):
        return str(embeddings.get("provider") or "")
    return ""


# --- Gemini API embedding ---

def _timed_out(exc: BaseException) -> bool:
    """Whether a network call failed by running out of its time."""
    import socket

    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    return isinstance(reason, (TimeoutError, socket.timeout))


# The Gemini API's models, which each request names.
GEMINI_API = "https://generativelanguage.googleapis.com/v1beta/models"


class _GeminiEmbedder:
    """Generates embeddings via Google Gemini API.

    Every request waits at most ``NETWORK_TIMEOUT`` seconds unless its caller
    gives less, and a request that times out is never retried (``timeouts``
    counts them): a network that hangs costs one wait, not one per text."""

    network = True

    def __init__(self, api_key: str, model: str = "gemini-embedding-2-preview"):
        self._api_key = api_key
        self._model = model
        self._dims = 3072
        # Why the latest call returned nothing. The API is called with the key
        # in the URL, so the key is scrubbed from anything kept here.
        self.last_error: str | None = None
        # Requests that ran out of their time, in this process.
        self.timeouts = 0

    @property
    def dims(self) -> int:
        return self._dims

    @property
    def model_name(self) -> str:
        return self._model

    def _failed(self, error: BaseException | str) -> None:
        if isinstance(error, BaseException) and _timed_out(error):
            self.timeouts += 1
        text = error if isinstance(error, str) else _describe_failure(error)
        self.last_error = text.replace(self._api_key, "<key>") if self._api_key else text

    def embed(self, text: str, *, timeout: float | None = None) -> list[float] | None:
        """Generate embedding for a single text, waiting at most ``timeout``
        seconds on the network (``NETWORK_TIMEOUT`` when not given)."""
        timeout = NETWORK_TIMEOUT if timeout is None else timeout
        url = f"{GEMINI_API}/{self._model}:embedContent?key={self._api_key}"
        payload = json.dumps({
            "model": f"models/{self._model}",
            "content": {"parts": [{"text": text}]}
        }).encode()

        req = urllib.request.Request(
            url, data=payload,
            headers={"Content-Type": "application/json"}
        )
        try:
            resp = urllib.request.urlopen(req, timeout=timeout)
            data = json.loads(resp.read())
            values = data.get("embedding", {}).get("values", [])
            if values:
                self._dims = len(values)
                self.last_error = None
                return values
            self._failed("the Gemini response held no embedding values")
            return None
        except Exception as exc:
            self._failed(exc)
            return None

    def batch_embed(
        self, texts: list[str], *, timeout: float | None = None, fallback: bool = True,
        deadline: float | None = None,
    ) -> list[list[float] | None]:
        """Embed multiple texts via batchEmbedContents API, ``NETWORK_CHUNK``
        texts to a request, waiting at most ``timeout`` seconds on each
        (``NETWORK_TIMEOUT`` when not given). A request that failed otherwise
        is retried one text at a time, unless ``fallback`` is False (the write
        path): then its texts come back as None, and wait for a later pass. A
        request that timed out is not retried, and no request follows it: the
        texts left come back as None, and wait. With ``deadline`` (a
        ``time.monotonic()`` moment), no request waits past it and none starts
        after it: the texts left come back as None."""
        timeout = NETWORK_TIMEOUT if timeout is None else timeout
        url = f"{GEMINI_API}/{self._model}:batchEmbedContents?key={self._api_key}"

        requests_list = []
        for text in texts:
            requests_list.append({
                "model": f"models/{self._model}",
                "content": {"parts": [{"text": text}]}
            })

        # Gemini's batch API takes up to 100 a request; fewer go, so that a
        # request fits in its time.
        all_results: list[list[float] | None] = []
        batch_size = NETWORK_CHUNK

        for i in range(0, len(requests_list), batch_size):
            batch = requests_list[i:i + batch_size]
            wait = timeout
            if deadline is not None:
                wait = min(timeout, deadline - time.monotonic())
                if wait <= 0:
                    all_results.extend([None] * (len(requests_list) - i))
                    break
            payload = json.dumps({"requests": batch}).encode()
            req = urllib.request.Request(
                url, data=payload,
                headers={"Content-Type": "application/json"}
            )

            try:
                resp = urllib.request.urlopen(req, timeout=wait)
                data = json.loads(resp.read())
                for emb in data.get("embeddings", []):
                    values = emb.get("values", [])
                    if values:
                        self._dims = len(values)
                        all_results.append(values)
                    else:
                        all_results.append(None)
            except Exception as exc:
                if _timed_out(exc):
                    # The network isn't answering: nothing more is asked of it.
                    self._failed(exc)
                    all_results.extend([None] * (len(requests_list) - i))
                    break
                if not fallback:
                    self._failed(exc)
                    all_results.extend([None] * len(batch))
                    continue
                # Fall back to individual calls for this batch, until one
                # times out.
                for number, r in enumerate(batch):
                    before = self.timeouts
                    text = r["content"]["parts"][0]["text"]
                    all_results.append(self.embed(text, timeout=timeout))
                    if self.timeouts > before:
                        all_results.extend([None] * (len(batch) - number - 1))
                        break
                else:
                    continue
                all_results.extend([None] * (len(requests_list) - i - len(batch)))
                break

        return all_results

# --- Local sentence-transformers fallback ---

# Whether local embeddings can run in this process, once checked.
_HAS_LOCAL = False
_LOCAL_CHECKED = False
# One check at a time. The import takes seconds (torch, transformers), and the
# cue's background index and recall's index are made at nearly the same
# moment: the second used to find the check marked done mid-import, with
# nothing available yet, and kept meaning search off for the whole session
# without a word (L15, Oct 11 2026: 47 of 62 sessions). Now it waits for the
# answer.
_LOCAL_CHECK_LOCK = threading.Lock()
# Why they cannot, when they cannot. status() reports it and `mnemos doctor`
# and the health card print it.
_LOCAL_UNAVAILABLE: str | None = None

_LOCAL_EXTRA_HINT = "pip install 'mnemos-continuity[embeddings]'"


def _check_local_deps() -> bool:
    """Whether local sentence-transformers can be imported in this process.

    Checked once per process. A failed import used to be swallowed as if the
    package were simply absent, so recall quietly seeded from keywords while
    thousands of stored embeddings sat unused. Not installed is a supported,
    keyword-only setup; installed but broken is a fault, and is logged once
    with its root cause.
    """
    global _LOCAL_CHECKED, _HAS_LOCAL, _LOCAL_UNAVAILABLE
    if _LOCAL_CHECKED or _HAS_LOCAL:
        return _HAS_LOCAL
    with _LOCAL_CHECK_LOCK:
        if not (_LOCAL_CHECKED or _HAS_LOCAL):
            if _join_shared(LOCAL_MODEL) is not None:
                # The machine's one copy loads it: importing it here too, only
                # to be sure it can be, is most of what sharing saves.
                _HAS_LOCAL, _LOCAL_UNAVAILABLE = True, None
            else:
                _import_local()
            # Marked done only once the answer is known.
            _LOCAL_CHECKED = True
        return _HAS_LOCAL


# Why recall matches words only here (``meaning_off``).
MEANING_NOT_INSTALLED = "not installed"
MEANING_NOT_DOWNLOADED = "not downloaded"
MEANING_BROKEN = "broken"


def _model_on_this_machine(model_name: str) -> bool:
    """Whether the local model's files are in the Hugging Face cache, as
    ``mnemos embeddings download`` leaves them. True whenever it can't be told
    (no Hub library to say where the cache is, a cache moved somewhere this
    doesn't look): a model is never called missing on a guess."""
    if os.environ.get("SENTENCE_TRANSFORMERS_HOME", "").strip():
        return True
    try:
        from huggingface_hub import constants

        cache = Path(constants.HF_HUB_CACHE).expanduser()
    except Exception:
        return True
    snapshots = cache / ("models--" + _hub_repo(model_name).replace("/", "--")) / "snapshots"
    try:
        return any(snapshot.is_dir() and any(snapshot.iterdir()) for snapshot in snapshots.iterdir())
    except OSError:
        return False


def _model_files() -> str:
    """The folder the local model's files are in, or "" when it can't be told."""
    named = os.environ.get("SENTENCE_TRANSFORMERS_HOME", "").strip()
    if named:
        return named
    try:
        from huggingface_hub import constants

        return str(constants.HF_HUB_CACHE)
    except Exception:
        return ""


def meaning_off(index: Any = None) -> str:
    """Why recall matches words only here, found without loading a model:
    ``MEANING_NOT_INSTALLED`` (the embeddings extra is missing),
    ``MEANING_NOT_DOWNLOADED`` (the model was never fetched),
    ``MEANING_BROKEN`` (installed, and failing; ``mnemos doctor`` says why), or
    ``""`` when meaning search can run, or it can't be told.

    ``index`` is a process's own ``EmbeddingIndex``, when it has one: what it
    found outranks a guess. Without one (a hook's process), only what costs
    nothing is looked at: whether the package can be found, and the model's
    files. Nothing is imported but the Hub's constants. Never raises: it
    decides a line that's added to what an agent reads, and that line is
    never worth a failure."""
    try:
        import importlib.util

        if index is not None:
            if not getattr(index, "available", False):
                reason = str(getattr(index, "unavailable_reason", "") or "")
                if "is not installed" in reason:
                    return MEANING_NOT_INSTALLED
                if "failed to load from this machine" in reason:
                    return MEANING_NOT_DOWNLOADED
                return MEANING_BROKEN
            embedder = getattr(index, "_embedder", None)
            if not isinstance(embedder, _LocalEmbedder) or getattr(index, "_verified", False):
                return ""
            return "" if _model_on_this_machine(embedder.model_name) else MEANING_NOT_DOWNLOADED
        choice = embedding_choice()
        if choice["provider"] == GEMINI:
            return ""
        if _LOCAL_CHECKED and not _HAS_LOCAL:
            return MEANING_NOT_INSTALLED if "is not installed" in (_LOCAL_UNAVAILABLE or "") else MEANING_BROKEN
        if not _HAS_LOCAL and importlib.util.find_spec("sentence_transformers") is None:
            return MEANING_NOT_INSTALLED
        return "" if _model_on_this_machine(choice["model"]) else MEANING_NOT_DOWNLOADED
    except Exception:
        return ""


# torch says this once, on macOS, when sentence-transformers is imported. It
# is about a feature Mnemos never uses, and it printed into `mnemos embeddings
# download` as if something were wrong.
_TORCH_NOTICE = "torch.distributed.elastic.multiprocessing.redirects"
# sentence-transformers draws a "Batches" bar on every encode whenever its
# encoding module's logger is at INFO, which a server logging at INFO makes it:
# a bar in the log for every capture and recall. That module has a different
# name in each major version, and every one sits under the package's logger.
_BAR_LOGGER = "sentence_transformers"


def _hush() -> None:
    """The model's libraries, quiet about what Mnemos never asks of them."""
    logging.getLogger(_TORCH_NOTICE).setLevel(logging.ERROR)
    logging.getLogger(_BAR_LOGGER).setLevel(logging.WARNING)


def _import_local() -> bool:
    """Import the local backend, recording whether it can run and why not."""
    global _HAS_LOCAL, _LOCAL_UNAVAILABLE
    _hush()
    try:
        import sentence_transformers  # noqa: F401
        import numpy  # noqa: F401
    except ModuleNotFoundError as exc:
        if exc.name in ("sentence_transformers", "numpy"):
            _LOCAL_UNAVAILABLE = f"sentence-transformers is not installed ({_LOCAL_EXTRA_HINT})"
            _log_once(
                "local-import", logging.INFO,
                "Local embeddings unavailable: %s.", _LOCAL_UNAVAILABLE,
            )
            return False
        _local_import_failed(exc)
        return False
    except Exception as exc:
        # transformers and torch raise far more than ImportError while
        # importing (AttributeError, OSError, RuntimeError). Anything escaping
        # here would take the whole memory runtime down with it.
        _local_import_failed(exc)
        return False
    _HAS_LOCAL = True
    _LOCAL_UNAVAILABLE = None
    return True


def _local_import_failed(exc: BaseException) -> None:
    global _LOCAL_UNAVAILABLE
    _LOCAL_UNAVAILABLE = (
        f"sentence-transformers is installed but failed to import: {_describe_failure(exc)}"
    )
    _log_once(
        "local-import", logging.WARNING,
        "Semantic recall is off in this process: %s. Recall seeds from keywords "
        "only.", _LOCAL_UNAVAILABLE,
    )


# The local models this process uses, one per name, shared by every index in
# it: the machine's one copy (``shared_model.SharedModel``), or one it loaded
# itself. A session's server made two: its runtime's (capture, recall,
# maintenance) and its cue answerer's, each about 100 MB, so thirty-three
# servers held thirty-three spare copies. Shared, the runtime's first save
# finds the model the answerer loaded at startup. A model that failed to load
# is not kept, so the next asking tries again.
_SHARED_MODELS: dict[str, Any] = {}
_SHARED_MODELS_LOCK = threading.Lock()
# Whether this process has settled on loading its own: asked once, not again
# by every index it opens.
_OWN_COPY = False
# One encode at a time per model: a fast tokenizer is not safe to call from
# two threads at once ("Already borrowed"), and the runtime and the answerer
# embed from different threads. An encode takes milliseconds; a batch is a
# few hundred at most, and the lock is let go between batches.
_ENCODE_LOCKS: dict[str, threading.Lock] = {}


def _shared_local_model(model_name: str) -> Any:
    """The one ``model_name`` this process uses: the machine's (``_join_shared``),
    or its own, loaded the first time it is asked for; a second asking while it
    loads waits for that load instead of making its own."""
    model = _join_shared(model_name)
    if model is not None:
        return model
    with _SHARED_MODELS_LOCK:
        model = _SHARED_MODELS.get(model_name)
        if model is None:
            model = _load_local_model(model_name)
            if model is not None:
                _SHARED_MODELS[model_name] = model
        return model


def _join_shared(model_name: str) -> Any:
    """The model this process already uses, or the machine's one copy
    (``mnemos.shared_model``), joined now; None when this process is to load
    its own. Only for the default model, and only where this process could
    load it too: the package is installed and the model's files are here. So
    sharing never decides whether there is meaning search, only who loads it."""
    global _OWN_COPY
    with _SHARED_MODELS_LOCK:
        model = _SHARED_MODELS.get(model_name)
        if model is None and model_name == LOCAL_MODEL and not _OWN_COPY:
            if _could_load(model_name):
                model = join_shared_copy(model_name, _model_files())
            if model is None:
                _OWN_COPY = True
            else:
                _SHARED_MODELS[model_name] = model
        return model


def _could_load(model_name: str) -> bool:
    """Whether this process could load the local model, as far as can be told
    without importing it."""
    import importlib.util

    try:
        found = all(importlib.util.find_spec(name) is not None for name in ("sentence_transformers", "numpy"))
    except (ImportError, ValueError):  # a package that isn't whole: the import says how
        return False
    return found and _model_on_this_machine(model_name)


def load_it_here() -> None:
    """From now on this process loads the model itself: the machine's shared
    copy won't answer it any more, or its question is whether it can (``mnemos
    doctor``, ``mnemos embeddings download``), and the shared copy answering
    says nothing about that."""
    global _OWN_COPY
    with _SHARED_MODELS_LOCK:
        _OWN_COPY = True
        for name in [name for name, model in _SHARED_MODELS.items() if isinstance(model, SharedModel)]:
            del _SHARED_MODELS[name]


def _encode_lock(model_name: str) -> threading.Lock:
    """The lock every encode with the model ``model_name`` holds."""
    with _SHARED_MODELS_LOCK:
        return _ENCODE_LOCKS.setdefault(model_name, threading.Lock())


class _LocalEmbedder:
    """Generates embeddings via local sentence-transformers, with the model
    this process shares (``_shared_local_model``)."""

    def __init__(self, model_name: str = "all-MiniLM-L6-v2"):
        self._model_name = model_name
        self._model: Any = None
        self._dims = 384
        # The machine's shared copy didn't answer in time: it is loading, or
        # the machine is too busy. The next asking may find it ready.
        self.still_loading = False

    @property
    def dims(self) -> int:
        return self._dims

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def _get_model(self):
        if self._model is None:
            self._model = _shared_local_model(self._model_name)
        return self._model

    def _encode(self, what: str | list[str], **options: Any) -> Any:
        """The model's ``encode``, normalized; None without a model. When the
        machine's shared copy won't answer this process any more, it loads its
        own and goes on."""
        model = self._get_model()
        if isinstance(model, SharedModel):
            self.still_loading = False
            try:
                return model.encode(what)  # it takes its own turns
            except NotReady:
                self.still_loading = True
                raise
            except NotShared as exc:
                log.warning("This process loads its own copy of the meaning model: %s", exc)
                # Not loaded, until it is: a load that fails now ends meaning
                # search here, as a first load that fails does.
                self._model = None
                load_it_here()
                model = self._get_model()
        if model is None:
            return None
        with _encode_lock(self._model_name):
            return model.encode(what, normalize_embeddings=True, **options)

    def embed(self, text: str) -> list[float] | None:
        vec = self._encode(text)
        return None if vec is None else vec.tolist()

    def batch_embed(self, texts: list[str]) -> list[list[float] | None]:
        vecs = self._encode(texts, batch_size=32)
        return [None] * len(texts) if vecs is None else [v.tolist() for v in vecs]


_DOWNLOAD_HINT = "if it was never downloaded, run: mnemos embeddings download"

# Where the local model runs, and on how many threads, in the one process that
# holds it for the machine or in one that loads its own. Every session's server
# loaded it then. Left to choose, it took the GPU on a Mac: 2.2 GB a process against
# 0.46 GB on the CPU, and about 35 ms a message against 5, with the same
# vectors (cosine 1.000000 against those stored from the GPU). With fourteen
# sessions open on one 36 GB machine, the servers held 26 GB, sat in swap
# while idle, and the cue's answer missed its window on 260 of 627 messages.
# One message takes the same 5 ms on one thread as on ten; a batch of 128
# passages 0.24 s on two, 0.15 s on ten. Two, so that many processes at
# once share the cores rather than each taking all of them.
LOCAL_DEVICE = "cpu"
LOCAL_THREADS = 2


def _hub_repo(model_name: str) -> str:
    """The Hub repository a sentence-transformers model name stands for."""
    return model_name if "/" in model_name else f"sentence-transformers/{model_name}"


_HUB_SWITCHES = ("HF_HUB_OFFLINE", "HF_HUB_DISABLE_TELEMETRY")


@contextmanager
def _hub_offline() -> Iterator[None]:
    """The Hugging Face libraries offline, telemetry off, for one load.

    ``local_files_only`` keeps a load from downloading, not from the network:
    on 2026-10-05, loading the model with huggingface_hub 1.33 fetched the
    Hub's list of agent harnesses, to name the agent in its user-agent. Offline
    it asks nothing. Both switches are put back afterwards, in the library and
    the environment, so ``mnemos embeddings download`` and anything else in
    the process find them as they were.
    """
    try:
        from huggingface_hub import constants
    except ImportError:  # no Hub library, nothing to keep offline
        yield
        return
    held = {name: getattr(constants, name, False) for name in _HUB_SWITCHES}
    held_env = {name: os.environ.get(name) for name in _HUB_SWITCHES}
    for name in _HUB_SWITCHES:
        setattr(constants, name, True)
        os.environ[name] = "1"
    try:
        yield
    finally:
        for name in _HUB_SWITCHES:
            setattr(constants, name, held[name])
            if held_env[name] is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = held_env[name]


def _load_local_model(model_name: str) -> Any:
    """The local model, from files already on this machine, never the network.

    A hanging network must not block recall, health or doctor, and the load
    happens on a session's first meaning search. A model that is not on disk
    fails at once, and semantic recall reports that it is off and why. The
    Hub libraries are offline while it loads (``_hub_offline``).
    """
    _limit_threads()
    with _hub_offline():
        return _load_cached_model(model_name)


def _limit_threads() -> None:
    """At most ``LOCAL_THREADS`` threads for the model's work in this process.
    Only a process that loads the model imports torch. Not inside a host
    (Hermes): that process is the host's, and whatever else runs in it has
    its own use for torch's threads."""
    from ..llm import host_secrets_active

    if host_secrets_active():
        return
    try:
        import torch
    except ImportError:  # no torch, no model: the load reports why
        return
    if torch.get_num_threads() > LOCAL_THREADS:
        torch.set_num_threads(LOCAL_THREADS)


@contextmanager
def _quiet_load() -> Iterator[None]:
    """A model load that prints nothing: no "Loading weights" bar, and no load
    report. transformers 5 prints one for any weight the checkpoint holds and
    the model doesn't use (``embeddings.position_ids``, harmless here), as
    "BertModel LOAD REPORT ... UNEXPECTED", into doctor, search and remember.
    Nor the Hub's notice on an anonymous download ("Please set a HF_TOKEN"):
    Mnemos needs no account. A download's own progress bar stays, and errors
    still raise. Each setting is turned down on its own, so a library without
    one still has the others turned down, and each is put back afterwards."""
    _hush()
    undo = []
    try:
        from transformers.utils import logging as hf_logging
    except ImportError:
        hf_logging = None
    try:
        from huggingface_hub.utils import logging as hub_logging
    except ImportError:
        hub_logging = None
    if hf_logging is not None:
        try:
            if hf_logging.is_progress_bar_enabled():
                hf_logging.disable_progress_bar()
                undo.append(hf_logging.enable_progress_bar)
        except AttributeError:
            pass
        undo += _quieter(hf_logging)
    if hub_logging is not None:
        undo += _quieter(hub_logging)
    try:
        yield
    finally:
        for step in reversed(undo):
            step()


def _quieter(library_logging: Any) -> list[Any]:
    """``library_logging`` (a Hugging Face library's logging module) set to
    say only errors, and the step that puts it back, or nothing when it has
    no such setting."""
    try:
        verbosity = library_logging.get_verbosity()
        library_logging.set_verbosity_error()
    except AttributeError:
        return []
    return [lambda: library_logging.set_verbosity(verbosity)]


def _load_cached_model(model_name: str) -> Any:
    """The model from its local files, by name, or by its path on a
    sentence-transformers too old to load by name from local files only."""
    from sentence_transformers import SentenceTransformer

    with _quiet_load():
        try:
            return SentenceTransformer(model_name, local_files_only=True, device=LOCAL_DEVICE)
        except TypeError:
            # sentence-transformers before local_files_only: load the cached
            # copy by its path, which never asks the Hub.
            from huggingface_hub import snapshot_download

            return SentenceTransformer(
                snapshot_download(repo_id=_hub_repo(model_name), local_files_only=True),
                device=LOCAL_DEVICE,
            )


def download_local_model(model_name: str = "all-MiniLM-L6-v2") -> str:
    """Download the local embedding model into the Hugging Face cache, and
    return its name.

    The one step that uses the network, taken only when someone asks for it
    (``mnemos embeddings download``); every other load is local only.
    """
    load_it_here()
    if not _check_local_deps():
        raise RuntimeError(_LOCAL_UNAVAILABLE or "sentence-transformers is unavailable")
    from sentence_transformers import SentenceTransformer

    with _quiet_load():
        SentenceTransformer(model_name)
    return model_name


def _batches(todo: list[tuple[Any, ...]], size: int) -> list[list[tuple[Any, ...]]]:
    """``todo`` (items whose third member is their passages) in order, in
    batches of whole items holding at most ``size`` passages each (an item
    with more is a batch of its own)."""
    batches: list[list[tuple[Any, ...]]] = []
    current: list[tuple[Any, ...]] = []
    count = 0
    for item in todo:
        if current and count + len(item[2]) > size:
            batches.append(current)
            current, count = [], 0
        current.append(item)
        count += len(item[2])
    if current:
        batches.append(current)
    return batches


# What makes a stored vector usable against a query of ``dims`` values, the
# one rule for every place that asks: it is one of this model's passages, cut
# by this scheme or a newer one (``_USABLE_PASSAGES``, the clause every such
# read selects with); it has ``dims`` values and its bytes are that many
# float32s (``_usable_shapes``); and its length is finite and not zero
# (``_usable_norm``: a zero vector has no direction to compare). A query
# whose length breaks that is no query: no row can be compared with it. The
# scorer (``_similarities``) scores no other row and says which it dropped;
# the coverage checks (``searchable``, ``lessons_searchable``) select with the
# same clause and take those verdicts, so they can't disagree; and nothing
# else is ever written (``_storable``). A vector already on disk that breaks
# the rule counts as missing.
_USABLE_PASSAGES = "model_name = ? AND scheme >= ?"  # (model, PASSAGE_SCHEME)


def _usable_shapes(rows: Sequence[Sequence[Any]], dims: int) -> list[int]:
    """The positions in ``rows`` (each ``(key, blob, stored_dims, ...)``) of
    vectors shaped for a query of ``dims`` values."""
    size = struct.calcsize(f"{dims}f")
    return [i for i, row in enumerate(rows) if row[2] == dims and len(row[1]) == size]


def _usable_norm(norm: float) -> bool:
    return math.isfinite(norm) and norm > 0


def _storable(values: Sequence[float] | None) -> bool:
    """Whether a vector just embedded may be written, or a query's be
    searched with: one ``_similarities`` could use, judged as stored (packed
    as float32s, as ``_to_bytes`` packs it)."""
    if not values:
        return False
    try:
        stored = struct.unpack(f"{len(values)}f", struct.pack(f"{len(values)}f", *values))
    except (OverflowError, struct.error, TypeError):
        return False
    return _usable_norm(math.sqrt(sum(v * v for v in stored)))


def _similarities(
    query_values: list[float], rows: Sequence[Sequence[Any]],
    dropped: list[int] | None = None,
) -> list[tuple[Any, float]]:
    """Cosine similarity of the query with each stored vector (rows of
    ``(key, blob, stored_dims, ...)``): ``(key, sim)`` for every row usable by
    the rule above; the positions in ``rows`` of the others go to
    ``dropped``, never scored (see ``EmbeddingIndex.search``)."""
    dims = len(query_values)
    shaped = _usable_shapes(rows, dims)
    if dropped is not None and len(shaped) < len(rows):
        fits = set(shaped)
        dropped.extend(i for i in range(len(rows)) if i not in fits)
    if not shaped:
        return []
    try:
        import numpy as np
    except ImportError:
        np = None
    if np is not None:
        query = np.asarray(query_values, dtype=np.float64)
        query_norm = float(np.linalg.norm(query))
        if not _usable_norm(query_norm):
            if dropped is not None:
                dropped.extend(shaped)  # no row can be compared with it
            return []
        matrix = np.frombuffer(
            b"".join(rows[i][1] for i in shaped), dtype=np.float32,
        ).reshape(len(shaped), dims).astype(np.float64)
        with np.errstate(invalid="ignore", over="ignore", divide="ignore"):
            norms = np.linalg.norm(matrix, axis=1)
            sims = (matrix @ (query / query_norm)) / norms
        keep = np.isfinite(norms) & (norms > 0)  # _usable_norm, for every row at once
        if keep.all():
            return [(rows[i][0], sim) for i, sim in zip(shaped, sims.tolist())]
        if dropped is not None:
            dropped.extend(i for i, ok in zip(shaped, keep.tolist()) if not ok)
        return [(rows[i][0], sim) for i, sim, ok in zip(shaped, sims.tolist(), keep.tolist()) if ok]
    query_norm = sum(v * v for v in query_values) ** 0.5
    if not _usable_norm(query_norm):
        if dropped is not None:
            dropped.extend(shaped)  # no row can be compared with it
        return []
    unit = [v / query_norm for v in query_values]
    scored = []
    for i in shaped:
        stored = struct.unpack(f"{dims}f", rows[i][1])
        norm = sum(v * v for v in stored) ** 0.5
        if _usable_norm(norm):
            scored.append((rows[i][0], sum(q * s for q, s in zip(unit, stored)) / norm))
        elif dropped is not None:
            dropped.append(i)
    return scored


class StoredPassages:
    """What a search read of its candidates' passages, besides their vectors:
    how many each has of each text it was cut from (``texts``: ``(item, text
    hash)`` to the number), and the lesson its lesson passage was cut from
    (``lessons``: item to hash)."""

    def __init__(self) -> None:
        self.texts: dict[tuple[str, str], int] = {}
        self.lessons: dict[str, str] = {}

    def take(self, rows: Iterable[Sequence[Any]]) -> None:
        """Take down ``(item, vector, dims, part, text hash)`` rows."""
        texts = self.texts
        for item_id, _, _, part, digest in rows:
            if part < LESSON_PART:
                key = (item_id, digest)
                texts[key] = texts.get(key, 0) + 1
            elif part == LESSON_PART:
                self.lessons[item_id] = digest


# --- Main index class ---

class EmbeddingIndex:
    """Embedding index for semantic similarity search.

    Backend, as the person chose it (``embedding_choice``):
      1. Local sentence-transformers (384 dims), the default, on this machine
      2. Gemini API (3072 dims), only when chosen and a GEMINI_API_KEY is found
      3. Disabled if the local model can't run here

    ``provider`` ("local" or "gemini") is a choice made in code, and outranks
    the person's settings; ``gemini_api_key`` on its own chooses nothing, as a
    key anywhere else doesn't.

    Usage:
        index = EmbeddingIndex(db_path="~/.mnemos/memory.db")
        index.index_engram("engram_abc123", "The user prefers dark mode")
        results = index.search("UI theme preferences", k=5)
    """

    def __init__(
        self,
        db_path: str | None = None,
        model_name: str | None = None,
        gemini_api_key: str | None = None,
        *,
        provider: str | None = None,
        read_only: bool = False,
    ) -> None:
        self._db_path = db_path
        # A read-only index (doctor, read-only runtimes) opens the database
        # read-only, creates no table and writes no vector.
        self._read_only = read_only
        self._conn: sqlite3.Connection | None = None
        self._embedder: _GeminiEmbedder | _LocalEmbedder | None = None
        self._available = False
        # Why semantic search is off, when it is; what the latest embedding
        # attempt hit, when it failed; whether one has succeeded here yet.
        self._unavailable_reason: str | None = None
        self._last_error: str | None = None
        self._verified = False
        # Whether passage_vectors marks each row's scheme (``_marks_scheme``).
        self._scheme_marked = False

        # Gemini only when chosen, and only with its key; local otherwise.
        choice = embedding_choice(provider, gemini_api_key=gemini_api_key)
        api_key = None
        if choice["provider"] == GEMINI:
            api_key = gemini_api_key or _load_env_key("GEMINI_API_KEY")

        if api_key:
            self._embedder = _GeminiEmbedder(api_key, model_name or choice["model"])
            self._available = True
        elif _check_local_deps():
            self._embedder = _LocalEmbedder(model_name or LOCAL_MODEL)
            self._available = True
        else:
            local = _LOCAL_UNAVAILABLE or "local embeddings are unavailable"
            self._unavailable_reason = (
                f"Gemini is chosen but no GEMINI_API_KEY is set, and {local}"
                if choice["chosen"] == GEMINI else local
            )

        if self._available and db_path and not read_only:
            self._init_table()

    def _init_table(self) -> None:
        conn = self._get_conn()
        if conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS embeddings (
                    engram_id TEXT PRIMARY KEY,
                    embedding BLOB NOT NULL,
                    model_name TEXT NOT NULL,
                    dims INTEGER NOT NULL
                )
            """)
            conn.execute(PASSAGE_TABLE_SQL)
            conn.commit()
            self._marks_scheme(conn, add=True)

    def _marks_scheme(self, conn: sqlite3.Connection, *, add: bool = False) -> bool:
        """Whether ``passage_vectors`` records each row's scheme. Without the
        column (a table R08's code made) no row counts: every item waits.

        With ``add``, a writable index adds it, marking each row there scheme
        1, in one transaction; the value is written into every row, because
        some SQLite builds report an added column's default as NULL in
        ``integrity_check``, which the store runs on its first open. A column
        another process added first, or a lock held past the wait, leaves the
        table as it finds it, and a later pass adds it. Never raises."""
        if self._scheme_marked:
            return True
        try:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(passage_vectors)")}
            if columns and "scheme" not in columns and add and not self._read_only:
                try:
                    if not conn.in_transaction:
                        conn.execute("BEGIN IMMEDIATE")
                    conn.execute(f"ALTER TABLE passage_vectors ADD COLUMN {_SCHEME_COLUMN}")
                    conn.execute(f"UPDATE passage_vectors SET scheme = {_FIRST_SCHEME}")
                    conn.commit()
                except sqlite3.Error:
                    if conn.in_transaction:
                        conn.rollback()
                columns = {row[1] for row in conn.execute("PRAGMA table_info(passage_vectors)")}
        except sqlite3.Error:
            return False
        self._scheme_marked = "scheme" in columns
        return self._scheme_marked

    def _get_conn(self) -> sqlite3.Connection | None:
        if not self._db_path:
            return None
        if self._conn is None:
            path = Path(self._db_path).expanduser()
            # Not tied to the thread that opened it: a server's runtime is
            # opened by its warm-up thread and used by the thread that
            # answers tool calls, one after the other, never at once
            # (simple_mcp.start_warm_up). The store's own connection is the same.
            if self._read_only:
                self._conn = sqlite3.connect(
                    f"{path.resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False,
                )
            else:
                self._conn = sqlite3.connect(str(path), check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
        return self._conn

    def _embed(self, text: str, *, timeout: float | None = None) -> list[float] | None:
        """One text's vector, or None. A network backend waits at most
        ``timeout`` seconds, ``NETWORK_TIMEOUT`` when not given, and a call
        that runs out of it gives None, as any failure does; the local model
        has no network to wait on."""
        if not self._available or not self._embedder:
            return None
        try:
            if isinstance(self._embedder, _GeminiEmbedder):
                values = self._embedder.embed(
                    text, timeout=NETWORK_TIMEOUT if timeout is None else timeout,
                )
            else:
                values = self._embedder.embed(text)
        except Exception as exc:
            self._embedding_failed(_describe_failure(exc))
            return None
        if values is None:
            self._embedding_failed(
                getattr(self._embedder, "last_error", None) or "the backend returned no vector"
            )
            return None
        self._verified = True
        self._last_error = None
        return values

    def _embedding_failed(self, detail: str) -> None:
        """Keep and log (once) why an embedding attempt produced nothing.

        Every caller swallows embedding failures so memory keeps working
        without them, which is right, but it meant a model that never loaded
        looked exactly like a healthy index.
        """
        embedder = self._embedder
        if isinstance(embedder, _LocalEmbedder) and not embedder.loaded:
            # The model never loaded, so every later call would fail the same
            # way, slowly. Stop trying, and say so. It loads only from files
            # on this machine, so a model never downloaded fails here, at once.
            self._available = False
            self._unavailable_reason = (
                f"the local model {embedder.model_name} failed to load from this "
                f"machine ({_DOWNLOAD_HINT}): {detail}"
            )
            _log_once(
                "local-model-load", logging.WARNING,
                "Semantic recall is off in this process: %s", self._unavailable_reason,
            )
            return
        self._last_error = detail
        _log_once(
            f"embed-failed:{self.backend}", logging.WARNING,
            "Embedding failed with %s: %s. Affected memories are stored without "
            "a vector and affected recalls seed from keywords only.",
            self.backend, detail,
        )

    def _to_bytes(self, values: list[float]) -> bytes:
        return struct.pack(f'{len(values)}f', *values)
    
    def _from_bytes(self, data: bytes, dims: int) -> list[float]:
        return list(struct.unpack(f'{dims}f', data))

    @property
    def available(self) -> bool:
        return self._available

    @property
    def still_loading(self) -> bool:
        """Whether the latest embedding failed only because the machine's one
        copy of the local model isn't ready yet: worth asking again soon."""
        return bool(getattr(self._embedder, "still_loading", False))

    @property
    def network(self) -> bool:
        """Whether embedding here waits on a network (the Gemini backend)."""
        return bool(getattr(self._embedder, "network", False))

    @property
    def timeouts(self) -> int:
        """Network calls that ran out of their time in this process (each
        skipped its meaning step): the watchdog counts them."""
        return int(getattr(self._embedder, "timeouts", 0) or 0)

    @property
    def backend(self) -> str:
        if isinstance(self._embedder, _GeminiEmbedder):
            return f"gemini ({self._embedder.model_name})"
        elif isinstance(self._embedder, _LocalEmbedder):
            return f"local ({self._embedder.model_name})"
        return "none"

    @property
    def unavailable_reason(self) -> str | None:
        """Why semantic search is off in this process, or None when it is on."""
        return None if self._available else (
            self._unavailable_reason or "no embedding backend is configured"
        )

    def warm(self) -> bool:
        """Load a local model now, so the first embedding doesn't wait for it.
        True when it is loaded. A network backend is left alone: warming it
        would ask the network for nothing."""
        embedder = self._embedder
        if not self._available or not isinstance(embedder, _LocalEmbedder):
            return False
        try:
            return embedder._get_model() is not None
        except Exception as exc:  # the first embedding reports it, as before
            log.info("The meaning model did not load ahead of time: %s: %s", type(exc).__name__, exc)
            return False

    def verify(self) -> bool:
        """Embed a short probe now, so status() reports a real attempt.

        Costs a model load on first use, which is why only `mnemos doctor`
        calls it; the server reports what its own recalls have seen.
        """
        return self._embed("mnemos semantic recall check") is not None

    def status(self, candidate_ids: Collection[str] | None = None) -> dict[str, Any]:
        """Plain facts about semantic search here. Reads, never writes.

        ``active`` is about this process: a backend is selected and has not
        failed. The counts are about the store: how many stored vectors came
        from the model this process embeds with — the only ones it can
        compare against — and how many came from other models. With
        ``candidate_ids`` (the memories recall may return), also how many of
        those have a comparable vector.
        """
        model = self._embedder.model_name if self._embedder else None
        backend = None
        if isinstance(self._embedder, _GeminiEmbedder):
            backend = "gemini"
        elif isinstance(self._embedder, _LocalEmbedder):
            backend = "local"
        by_model = self._stored_by_model()
        status: dict[str, Any] = {
            "active": self._available,
            "backend": backend,
            "model": model,
            "reason": self.unavailable_reason,
            "verified": self._verified,
            "last_error": self._last_error,
            "embeddings_stored": sum(by_model.values()),
            "embeddings_usable": by_model.get(model, 0) if model and self._available else 0,
            "embeddings_by_model": by_model,
        }
        status["passages_stored"] = self._passages_stored(model) if model else 0
        if candidate_ids is not None:
            status["memories"] = len(candidate_ids)
            status["memories_searchable"] = (
                len(self._ids_with_vectors(model) & set(candidate_ids))
                if model and self._available else 0
            )
        return status

    def _passages_stored(self, model: str) -> int:
        """Passages recall can use: this model's, cut by this scheme or a newer one."""
        conn = self._existing_conn()
        if conn is None or not self._marks_scheme(conn):
            return 0
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM passage_vectors WHERE model_name = ? AND scheme >= ?",
                (model, PASSAGE_SCHEME),
            ).fetchone()
        except sqlite3.OperationalError:
            return 0  # no passage table: nothing was cut into passages here
        return int(row[0]) if row else 0

    def _existing_conn(self) -> sqlite3.Connection | None:
        """The connection, but only for a database that already exists.

        sqlite3.connect creates a missing file, and a status read must never
        bring a store into being.
        """
        if not self._db_path or not Path(self._db_path).expanduser().exists():
            return None
        return self._get_conn()

    def _stored_by_model(self) -> dict[str, int]:
        conn = self._existing_conn()
        if conn is None:
            return {}
        try:
            rows = conn.execute(
                "SELECT model_name, COUNT(*) FROM embeddings GROUP BY model_name"
            ).fetchall()
        except sqlite3.OperationalError:
            return {}  # no embeddings table: nothing was ever embedded here
        return {row[0]: int(row[1]) for row in rows}

    def _ids_with_vectors(self, model: str) -> set[str]:
        """Ids recall can compare with a query by this model: a whole-text
        vector, or passages cut by this scheme or a newer one."""
        conn = self._existing_conn()
        if conn is None:
            return set()
        queries = [("SELECT engram_id FROM embeddings WHERE model_name = ?", (model,))]
        if self._marks_scheme(conn):
            queries.append((
                "SELECT DISTINCT item_id FROM passage_vectors WHERE model_name = ? AND scheme >= ?",
                (model, PASSAGE_SCHEME),
            ))
        ids: set[str] = set()
        for sql, params in queries:
            try:
                ids.update(row[0] for row in conn.execute(sql, params).fetchall())
            except sqlite3.OperationalError:
                continue  # that table was never created here
        return ids

    def index_engram(self, engram_id: str, content: str) -> bool:
        if not self._available or not self._embedder or self._read_only:
            return False

        # Called on the write path (Encoder.finish, after a capture): a slow
        # provider must not hold the capture. Without the vector, the memory
        # waits for passages, which recall uses first anyway.
        values = self._embed(content, timeout=WRITE_NETWORK_TIMEOUT)
        if values is None or not _storable(values):
            return False  # nothing, or a vector no search could use

        conn = self._get_conn()
        if conn is None:
            return False

        # Committed, or rolled back before it raises: a failed write left
        # open would hold the store's write lock for every other writer.
        try:
            conn.execute(
                "INSERT OR REPLACE INTO embeddings "
                "(engram_id, embedding, model_name, dims) VALUES (?, ?, ?, ?)",
                (engram_id, self._to_bytes(values), self._embedder.model_name, len(values)),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        return True

    def search(
        self,
        query: str,
        k: int = 10,
        exclude_ids: set[str] | None = None,
        *,
        timeout: float | None = None,
    ) -> list[tuple[str, float]]:
        """The ``k`` stored whole-text vectors closest to ``query``. A network
        backend waits at most ``timeout`` seconds to embed it
        (``NETWORK_TIMEOUT`` when not given); on a timeout, nothing."""
        if not self._available or not self._embedder:
            return []

        query_values = self._embed(query, timeout=timeout)
        if query_values is None:
            return []

        conn = self._get_conn()
        if conn is None:
            return []

        # Only vectors from the model that embedded the query share its space.
        # Equal size is not enough: gemini-embedding-2 and
        # gemini-embedding-2-preview both produce 3072 values and one store
        # can hold both, so a size check alone would score one model's
        # vectors in the other's space. It also stops every search from
        # reading and unpacking vectors it could never use.
        rows = conn.execute(
            "SELECT engram_id, embedding, dims FROM embeddings WHERE model_name = ?",
            (self._embedder.model_name,),
        ).fetchall()

        if not rows:
            return []

        exclude = exclude_ids or set()
        results: list[tuple[str, float]] = []

        # Normalize query vector
        q_norm = sum(v * v for v in query_values) ** 0.5
        if not _usable_norm(q_norm):
            return []
        query_normalized = [v / q_norm for v in query_values]

        for row in rows:
            eid = row["engram_id"]
            if eid in exclude:
                continue

            dims = row["dims"]
            blob = row["embedding"]
            # Skip, never score, a vector the rule above _similarities finds
            # unusable (another size, bytes that disagree with its dims, a
            # zero or non-finite length) rather than letting one bad row
            # raise out of the whole search, which callers swallow as "no
            # semantic seeds" for every query.
            if not _usable_shapes([(eid, blob, dims)], len(query_normalized)):
                continue
            stored = self._from_bytes(blob, dims)

            # Cosine similarity
            s_norm = sum(v * v for v in stored) ** 0.5
            if not _usable_norm(s_norm):
                continue
            
            dot = sum(q * s for q, s in zip(query_normalized, stored))
            similarity = dot / s_norm
            results.append((eid, round(similarity, 4)))

        results.sort(key=lambda x: x[1], reverse=True)
        return results[:k]

    def share_embedder(self, other: "EmbeddingIndex") -> bool:
        """Embed with ``other``'s backend, and the model it has loaded, when
        both would embed the same way (the same backend and model): one model
        for a process that keeps several indexes (``mnemos interface``),
        rather than one load of it each. Returns whether it does now."""
        mine, theirs = self._embedder, other._embedder
        if (
            mine is None or theirs is None or type(mine) is not type(theirs)
            or mine.model_name != theirs.model_name
        ):
            return False
        self._embedder = theirs
        return True

    def embed_query(self, text: str) -> list[float] | None:
        """``text``'s vector, as recall compares it with the passages; None
        when embedding it failed (a network backend that timed out, a model
        that won't load; the failure is kept and logged once, as any) or gave
        a vector no search could use (``_storable``: a zero or non-finite
        length). Then meaning can't run for it, and a caller should act as if
        it were off."""
        values = self._embed(text)
        return values if values is not None and _storable(values) else None

    def impact_vectors(self, impacts: dict[str, str]) -> dict[str, list[float]]:
        """Vectors for the agent's impact lines: the lesson passages recall
        already stored where their words still match and the vector is usable
        (the one rule above ``_USABLE_PASSAGES``), else embedded now, in
        batches of 32 started within ``WRITE_EMBED_SECONDS``, and not kept;
        what the time doesn't reach, or what comes back unusable, is left out
        this cycle."""
        if not self._available or not self._embedder:
            return {}
        vectors: dict[str, list[float]] = {}
        conn = self._existing_conn()
        if conn is not None:
            try:
                rows = conn.execute(
                    "SELECT item_id, embedding, dims, text_hash FROM passage_vectors "
                    "WHERE model_name = ? AND part = ?",
                    (self._embedder.model_name, LESSON_PART),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
            rows = [row for row in rows if row[0] in impacts and row[3] == text_hash(impacts[row[0]])]
            for i in _usable_shapes(rows, self._embedder.dims):
                values = self._from_bytes(rows[i][1], rows[i][2])
                if _usable_norm(math.sqrt(sum(v * v for v in values))):
                    vectors[rows[i][0]] = values
        missing = [item_id for item_id in impacts if item_id not in vectors]
        deadline = time.monotonic() + WRITE_EMBED_SECONDS
        for start in range(0, len(missing), _IMPACT_BATCH):
            if time.monotonic() > deadline:
                break
            batch = missing[start:start + _IMPACT_BATCH]
            try:
                embedded = self._embed_many([impacts[item_id] for item_id in batch], deadline=deadline)
            except Exception:
                embedded = []
            for item_id, values in zip(batch, embedded or []):
                if values is not None:
                    values = [float(v) for v in values]
                    if _storable(values):
                        vectors[item_id] = values
        return vectors

    def search_candidates(
        self,
        query: str,
        candidates: Collection[str],
        *,
        k: int = 30,
        floor: float = 0.0,
        texts: Mapping[str, str] | None = None,
        length_penalty: float | None = None,
        query_vector: Sequence[float] | None = None,
        unusable: dict[str, set[str]] | None = None,
        stored: StoredPassages | None = None,
        passages_only: bool = False,
        timeout: float | None = None,
    ) -> list[tuple[str, float]]:
        """The ``candidates`` closest in meaning to ``query``: at most ``k``,
        none whose best similarity is below ``floor``, each with that best
        similarity, in the order of its meaning score: the best similarity
        less ``length_penalty`` (λ; None: ``LENGTH_PENALTY``) times the log of
        how many of its vectors were scored. The penalty orders and chooses
        the top ``k``; the floor and the numbers are the similarity's.

        Only the candidates are scored, and only then is the top taken. Recall
        passes what it may return: the memories live in the caller's scope and
        its notes, or its handoffs alone. ``search`` takes its top over every
        stored vector; on a real store 3,746 of them, 202 in scope, so across
        twelve cues 14 of 240 meaning hits survived the scope check afterwards.

        Each candidate counts by its best vector from this model: its passages
        (``passages``: its sentence windows and its whole text), or its
        whole-text vector while it has no passages yet. Passages cut by an
        older scheme are stale and never count: the item waits to be indexed
        again, like one with none. ``texts`` gives the words some candidates
        hold now (recall passes the notes'): passages cut from other words are
        stale too and never count, so a note rewritten in place (by code older
        than this, say) is never found by its old meaning. It waits as well.
        ``query_vector`` is ``query``'s own vector (``embed_query``), when the
        caller has it: then nothing is embedded here. With ``unusable``, it
        says which candidates had a vector it couldn't use (the rule above
        ``_similarities``: another size, bytes that disagree, a zero or a
        non-finite length): ``"text"`` holds the items with such a text
        passage, ``"lesson"`` those whose lesson passage was one. The coverage
        checks read these verdicts, so they judge a vector as the scorer did.
        ``stored`` takes down what the search read of each candidate's
        passages, so those checks needn't read them all again.

        With ``passages_only``, a candidate counts by its passages alone: one
        with none is not scored by its whole-text vector, and the
        ``embeddings`` table is not read. Maintenance asks this way for the
        memories it may link (``connection_discovery``), by the scoring recall
        uses; a memory waits for its passages to be found there. ``timeout``
        is how long a network backend may take to embed ``query`` (None:
        ``NETWORK_TIMEOUT``); nothing is embedded with ``query_vector``.
        """
        if not self._available or not self._embedder or not candidates:
            return []
        wanted = set(candidates)
        conn = self._existing_conn()
        if conn is None:
            return []
        query_values = (
            list(query_vector) if query_vector is not None else self._embed(query, timeout=timeout)
        )
        if query_values is None:
            return []
        model = self._embedder.model_name
        cut = self._rows_for(
            conn, "SELECT item_id, embedding, dims, part, text_hash FROM passage_vectors "
            f"WHERE {_USABLE_PASSAGES} AND item_id IN ({{}})",
            (model, PASSAGE_SCHEME), wanted,
        ) if self._marks_scheme(conn) else []
        if stored is not None:
            stored.take(cut)
        now = {item_id: text_hash(text) for item_id, text in (texts or {}).items()}
        rows = [row for row in cut if row[0] not in now or now[row[0]] == row[4]] if now else list(cut)
        passages = len(rows)  # then whole-text vectors, for items with no passage
        without = wanted - {row[0] for row in cut}
        if without and not passages_only:
            rows += self._rows_for(
                conn, "SELECT engram_id, embedding, dims FROM embeddings "
                "WHERE model_name = ? AND engram_id IN ({})", (model,), without,
            )
        dropped: list[int] | None = [] if unusable is not None else None
        best: dict[str, float] = {}
        scored: dict[str, int] = {}
        for item_id, similarity in _similarities(query_values, rows, dropped):
            if item_id not in best:
                best[item_id], scored[item_id] = similarity, 1
                continue
            scored[item_id] += 1
            if similarity > best[item_id]:
                best[item_id] = similarity
        if unusable is not None:
            for i in dropped or ():
                if i < passages:  # a whole-text vector is no passage: nothing to say
                    item_id, part = rows[i][0], rows[i][3]
                    if part < LESSON_PART:
                        unusable.setdefault("text", set()).add(item_id)
                    elif part == LESSON_PART:
                        unusable.setdefault("lesson", set()).add(item_id)
        penalty = LENGTH_PENALTY if length_penalty is None else float(length_penalty)
        ranked = sorted(
            (item_id for item_id, similarity in best.items() if similarity >= floor),
            key=lambda item_id: -round(best[item_id] - penalty * math.log(scored[item_id]), 4),
        )
        return [(item_id, round(best[item_id], 4)) for item_id in ranked[:k]]

    def searchable(
        self, now: Mapping[str, str], *, text_of: Callable[[str], str],
        unusable: Mapping[str, Collection[str]], stored: StoredPassages,
    ) -> set[str]:
        """Which items meaning can find in full now, of those ``now`` gives the
        hash of the words of (``text_hash``): items whose passages from this
        model, cut by this scheme or a newer one (``stored``, what the search
        read), were cut from those words (the same hash), read all of them,
        and could all be used. An item with more passages than
        ``PASSAGE_LIMIT`` has a tail no vector reads (``passages_cut_short``);
        one with a passage the scorer couldn't use (``unusable["text"]``,
        ``search_candidates``'s verdicts on the same query) has words no
        vector reads. None while semantic search is off.

        A backend being configured says nothing about this: a memory not yet
        indexed, one that failed, one corrected since (its words and the
        full-text index changed; its vectors wait for the next pass), or a
        store indexed by another model has nothing to find it by, or only its
        old words. A whole-text vector from capture holds no hash, so it
        can't show it was made from the words there now, and doesn't count.
        ``text_of`` gives an item's words, asked only of the few with as many
        passages as one may have. Embeds nothing."""
        if not self._available or not self._embedder:
            return set()
        found: set[str] = set()
        for (item_id, digest), count in stored.texts.items():
            if digest != now.get(item_id):
                continue  # cut from other words: a correction since, say
            if count >= PASSAGE_LIMIT and passages_cut_short(text_of(item_id)):
                continue  # its tail has no vector
            if item_id in unusable.get("text", ()):
                continue  # a passage no search could use counts as missing
            found.add(item_id)
        return found

    def lessons_searchable(
        self, lessons: Mapping[str, str], *, unusable: Mapping[str, Collection[str]],
        stored: StoredPassages,
    ) -> set[str]:
        """Which of ``lessons`` (memory id to the lesson's words now) meaning
        can find by the lesson itself: a lesson passage (``LESSON_PART``) from
        this model, cut by this scheme or a newer one (``stored``, what the
        search read), from these words, that the scorer could use (not in ``unusable["lesson"]``). A memory's other
        passages say nothing about its lesson's: written after the capture,
        the lesson waits for its own."""
        if not self._available or not self._embedder:
            return set()
        dropped = unusable.get("lesson", ())
        return {
            item_id for item_id, digest in stored.lessons.items()
            if item_id in lessons and digest == _lesson_hash(lessons[item_id])
            and item_id not in dropped
        }

    @staticmethod
    def _rows_for(
        conn: sqlite3.Connection, sql: str, params: tuple[Any, ...], ids: Collection[str],
    ) -> list[tuple[Any, ...]]:
        """``sql``'s rows for ``ids`` (its ``params`` first), its ``{}`` standing
        for them; none when the table was never created here. One statement
        and plain tuples: recall reads every live memory's vectors this way on
        every question, some 20,000 rows on a store of 3,600 memories."""
        cursor = conn.cursor()
        cursor.row_factory = None
        try:
            return cursor.execute(
                sql.format("SELECT value FROM json_each(?)"), (*params, json.dumps(sorted(ids))),
            ).fetchall()
        except sqlite3.OperationalError:
            return []

    def passage_hashes(self, item_ids: Iterable[str]) -> dict[str, str]:
        """For each of ``item_ids`` with passages from this model, cut by this
        scheme or a newer one, the text they were cut from (``text_hash``).
        An item missing here waits to be indexed. Whether an item waits is
        ``waiting``'s to say: it also asks about the lesson."""
        return self._part_hashes(item_ids, 0)

    def lesson_hashes(self, item_ids: Iterable[str]) -> dict[str, str]:
        """For each of ``item_ids`` with a lesson passage from this model, cut
        by this scheme or a newer one, the lesson it was cut from."""
        return self._part_hashes(item_ids, LESSON_PART)

    def _part_hashes(self, item_ids: Iterable[str], part: int) -> dict[str, str]:
        if not self._embedder:
            return {}
        conn = self._existing_conn()
        if conn is None or not self._marks_scheme(conn):
            return {}
        return {
            item_id: digest for item_id, digest in self._rows_for(
                conn, "SELECT item_id, text_hash FROM passage_vectors "
                f"WHERE {_USABLE_PASSAGES} AND part = ? AND item_id IN ({{}})",
                (self._embedder.model_name, PASSAGE_SCHEME, part), set(item_ids),
            )
        }

    def waiting(
        self,
        items: Iterable[tuple[str, str]],
        *,
        lessons: Mapping[str, str] | None = None,
    ) -> list[str]:
        """The ids of ``items`` (``(id, text)``) whose passages from this model,
        cut by this scheme or a newer one, are not those of their words now:
        none, cut from other words, or without the lesson ``lessons`` gives the
        item (or with one it no longer has, or another). Every count of what
        waits (indexing, health, the watchdog) asks this."""
        items = [(item_id, text) for item_id, text in items if (text or "").strip()]
        ids = [item_id for item_id, _ in items]
        stored, taught = self.passage_hashes(ids), self.lesson_hashes(ids)
        lessons = lessons or {}
        return [
            item_id for item_id, text in items
            if stored.get(item_id) != text_hash(text)
            or taught.get(item_id) != _lesson_hash(lessons.get(item_id))
        ]

    def index_passages(
        self,
        items: Iterable[tuple[str, str]],
        *,
        lessons: Mapping[str, str] | None = None,
        budget: int | None = None,
        seconds: float | None = None,
    ) -> dict[str, int]:
        """Cut each ``(item_id, text)`` into passages and store a vector for
        each, marked with this scheme, replacing what this model stored for
        that item before; items whose passages already match their text, cut
        by this scheme or a newer one, are skipped (``waiting``). ``lessons``
        gives a memory's lesson (``written_lesson``), stored as one more
        passage, part ``LESSON_PART``, with its own hash: an item whose lesson
        changed is cut again although its words did not.

        ``budget`` bounds the passages embedded in one call. An item is never
        half-written: one whose passages do not fit in what is left of the
        budget, even the first, is not started, costs no embedding call and
        waits for a pass with room (the scheduled job's budget holds any item
        whole, and ``mnemos embeddings index`` has none). ``seconds`` (the
        write path: ``WRITE_EMBED_SECONDS``) sets one deadline for the pass:
        embedding calls go in small batches, no request starts after the
        deadline, a network backend waits on each until it at most (and at
        most ``WRITE_NETWORK_TIMEOUT``) with no retry, the first batch that
        yields nothing ends the pass, and what the time does not cover waits.
        The local model's one-time load comes before the clock. Nothing here
        raises: a failure leaves items waiting. Returns how many items and
        passages were written and how many items still wait.
        """
        done = {"items": 0, "passages": 0, "waiting": 0}
        if not self._available or not self._embedder or self._read_only:
            return done
        conn = self._get_conn()
        if conn is None:
            return done
        items = [(item_id, text) for item_id, text in items if (text or "").strip()]
        if not self._marks_scheme(conn, add=True):
            # A table that cannot mark its rows' scheme yet: what this pass
            # wrote would count as an older cut. Everything waits for the next.
            done["waiting"] = len(items)
            return done
        lessons = lessons or {}
        stale = set(self.waiting(items, lessons=lessons))
        todo: list[tuple[str, str, list[str], str | None]] = []
        planned = 0
        for item_id, text in items:
            if item_id not in stale:
                continue
            parts = passages(text)
            taught = _lesson_hash(lessons.get(item_id))
            if taught is not None:
                parts = [*parts, lesson_passage(lessons[item_id])]
            if budget is not None and planned + len(parts) > budget:
                # Up to 161 passages (a long handoff) against 64 on a
                # capture's automatic pass: it waits, and what fits goes on.
                done["waiting"] += 1
                continue
            todo.append((item_id, text_hash(text), parts, taught))
            planned += len(parts)
        if not todo:
            return done
        deadline: float | None = None
        if seconds is None:
            batches = [todo]
        else:
            if isinstance(self._embedder, _LocalEmbedder):
                try:
                    self._embedder._get_model()
                except Exception as exc:
                    self._embedding_failed(_describe_failure(exc))
                    done["waiting"] += len(todo)
                    return done
            batches = _batches(todo, _WRITE_CHUNK)
            # One deadline for the whole pass. Each batch used to get its own
            # wait, and a batch of more than 100 passages is two requests to
            # a network backend, each given all of it: a provider that never
            # answered held a 2 s write for 4 s.
            deadline = time.monotonic() + seconds
        embedded: list[tuple[str, str, list[list[float]], str | None]] = []
        for number, batch in enumerate(batches):
            if deadline is not None and time.monotonic() >= deadline:
                done["waiting"] += sum(len(rest) for rest in batches[number:])
                break
            flat = [part for _, _, parts, _ in batch for part in parts]
            try:
                vectors = self._embed_many(flat, deadline=deadline)
            except Exception as exc:
                self._embedding_failed(_describe_failure(exc))
                done["waiting"] += sum(len(rest) for rest in batches[number:])
                break
            position = 0
            kept = 0
            for item_id, digest, parts, taught in batch:
                values = vectors[position:position + len(parts)]
                position += len(parts)
                if len(values) != len(parts) or not all(_storable(v) for v in values):
                    # Missing, or a vector no search could use (a zero or a
                    # non-finite length): never written; the item waits.
                    done["waiting"] += 1
                    continue
                embedded.append((item_id, digest, values, taught))
                kept += 1
            if not kept:
                failure = getattr(self._embedder, "last_error", None)
                if failure:
                    self._embedding_failed(failure)
                if seconds is not None:
                    # Nothing came back: fail fast, and the rest waits.
                    done["waiting"] += sum(len(rest) for rest in batches[number + 1:])
                    break
        if not embedded:
            return done
        model = self._embedder.model_name
        written = {"items": 0, "passages": 0}
        try:
            for item_id, digest, values, taught in embedded:
                conn.execute(
                    "DELETE FROM passage_vectors WHERE item_id = ? AND model_name = ?",
                    (item_id, model),
                )
                # The text's own passages keep the text's hash, as scheme 2
                # wrote it; the lesson's row keeps the lesson's.
                rows = [(part, digest, v) for part, v in enumerate(values)]
                if taught is not None:
                    rows[-1] = (LESSON_PART, taught, values[-1])
                conn.executemany(
                    "INSERT INTO passage_vectors "
                    "(item_id, model_name, part, text_hash, dims, embedding, scheme) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [
                        (item_id, model, part, hashed, len(v), self._to_bytes(v), PASSAGE_SCHEME)
                        for part, hashed, v in rows
                    ],
                )
                written["items"] += 1
                written["passages"] += len(values)
            conn.commit()
        except sqlite3.Error as exc:
            # Another writer holds the lock, or the table is missing. Nothing
            # of this call was kept; it waits for the next one, and recall
            # meanwhile uses the whole-text vectors and the words.
            conn.rollback()
            _log_once(
                "passages-write", logging.WARNING,
                "Passage vectors were not written: %s", _describe_failure(exc),
            )
            done["waiting"] += len(embedded)
            return done
        except BaseException:
            conn.rollback()
            raise
        done.update(written)
        return done

    def _embed_many(self, texts: list[str], *, deadline: float | None = None) -> list[Any]:
        """Vectors for ``texts``. With ``deadline`` (the write path: a
        ``time.monotonic()`` moment), a network backend starts no request
        after it, waits on each until it at most (and at most
        ``WRITE_NETWORK_TIMEOUT``), and does not retry one text at a time: a
        text it could not embed gives None. Without one, each request still
        waits at most ``NETWORK_TIMEOUT``, and one that times out ends the
        call (``_GeminiEmbedder.batch_embed``)."""
        if deadline is not None and isinstance(self._embedder, _GeminiEmbedder):
            return self._embedder.batch_embed(
                texts, timeout=WRITE_NETWORK_TIMEOUT, fallback=False, deadline=deadline,
            )
        return self._embedder.batch_embed(texts)

    def batch_index(self, items: list[tuple[str, str]]) -> int:
        if not self._available or not self._embedder or self._read_only:
            return 0

        conn = self._get_conn()
        if conn is None:
            return 0

        texts = [content for _, content in items]
        try:
            all_values = self._embedder.batch_embed(texts)
        except Exception as exc:
            self._embedding_failed(_describe_failure(exc))
            return 0

        count = 0
        try:
            for (engram_id, _), values in zip(items, all_values):
                if values is None or not _storable(values):
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO embeddings "
                    "(engram_id, embedding, model_name, dims) VALUES (?, ?, ?, ?)",
                    (engram_id, self._to_bytes(values), self._embedder.model_name, len(values)),
                )
                count += 1

            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        return count

    def remove(self, engram_id: str) -> None:
        if self._read_only:
            return
        conn = self._get_conn()
        if conn:
            try:
                conn.execute("DELETE FROM embeddings WHERE engram_id = ?", (engram_id,))
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def count(self) -> int:
        conn = self._get_conn()
        if conn is None:
            return 0
        row = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()
        return row[0] if row else 0

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None
