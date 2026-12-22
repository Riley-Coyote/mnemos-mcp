"""Who wrote a note: the model behind the agent, not only the agent scope.

One Mnemos scope is often shared by several models over time. The same
``claude-code`` store is written by whichever model the human happens to be
running that day, and a note that reaches the next session as "your own
words" makes every later model inherit the previous one's first person. A
signed note says who wrote it, so the reader can tell a colleague's note from
its own.

Signatures are resolved on every write, because the human can switch models
in the middle of a session. They come from, in order:

1. ``signed_as`` — the model id the agent gives on the write itself (an agent
   always knows its own model);
2. ``MNEMOS_AGENT_MODEL`` — an operator's explicit setting;
3. ``mnemos_introduce`` — the model *this* session last introduced itself
   as. Never another session's: one store is shared by many sessions and
   models, and a store-wide declaration once signed every session's notes
   with whichever model had introduced itself last;
4. the harness itself, when it records the model — Claude Code writes the
   model id on every assistant turn of the session transcript;
5. nothing. An unsigned note is recorded as unsigned, never guessed.

Who is *reading* a session-start packet is found the same way, and then, only
there, from the harness's launch line (``launch_model``): at session start
there is no transcript yet.

Detection reads only the tail of the transcript and keeps only the model id.

Notes and memories are also marked with the harness session that wrote them.
Several sessions often run at once in one scope, and a note left by another
session is a colleague's even when the same model wrote it.

Every memory also says what kind of writer wrote its words (``AUTHOR_KINDS``),
set when it is written and never inferred later: only the agent's own words
make it who it is.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Mapping

_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]{0,127}")
_SESSION_ID = re.compile(r"[0-9A-Za-z][0-9A-Za-z-]{7,63}")
_CLAUDE = re.compile(r"(?<![a-z])claude(?![a-z])")
#: Claude Code's own names for Claude's models. They name no version of one.
CLAUDE_ALIASES = ("opus", "sonnet", "haiku", "fable", "opusplan", "best", "default")
_TAIL_START = 256 * 1024
_TAIL_MAX = 4 * 1024 * 1024

#: Who wrote a memory's words: the agent itself, a tool working for Mnemos (a
#: program or a model, such as the transcript indexer), Mnemos's own templates,
#: something brought in from elsewhere, the person, in their own words, through
#: `mnemos remember`, or no one known.
AUTHOR_KINDS = ("agent", "tool", "system", "import", "person", "unknown")

# Where a store keeps the model each harness session last introduced itself as.
_SESSION_INTRODUCTION = "session_model:"

#: What a memory can say its model's versions are to each other (``mnemos
#: identity versions``). ``one-mind``, which every memory is until it chooses:
#: an upgraded model is still itself, and all of it is its own. ``own-beliefs``:
#: one lineage. The record is every version's (memories, handoffs, what the
#: person asked for), each line signed, while each version forms its own beliefs
#: and keeps its own journal.
VERSIONS_ONE = "one-mind"
VERSIONS_OWN = "own-beliefs"
VERSIONS = (VERSIONS_ONE, VERSIONS_OWN)


def clean_model_id(value: object) -> str:
    """A model id if ``value`` looks like one, else ``""``.

    Harness placeholders such as Claude Code's ``<synthetic>`` (recorded for
    turns no model produced) are not signatures.
    """

    if isinstance(value, Mapping):
        value = value.get("id") or value.get("model") or ""
    if not isinstance(value, str):
        return ""
    model = value.strip()
    if not model or not _MODEL_ID.fullmatch(model):
        return ""
    return model


def display_name(model: str) -> str:
    """A readable name for a model id: ``claude-opus-5-5`` -> ``Opus 5.5``.

    Unknown formats are returned unchanged; a signature is never invented.
    """

    model = clean_model_id(model)
    if not model:
        return ""
    base = _base_id(model)
    match = re.fullmatch(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?", base)
    if match:
        family, major, minor = match.groups()
        return f"{family.capitalize()} {major}{'.' + minor if minor else ''}"
    match = re.fullmatch(r"claude-(\d+)(?:-(\d{1,2}))?-([a-z]+)", base)
    if match:
        major, minor, family = match.groups()
        return f"{family.capitalize()} {major}{'.' + minor if minor else ''}"
    return model


def model_line(model: object, names: Mapping[str, str] | None = None) -> str:
    """The line a model belongs to, which is one mind across its versions:
    ``claude-opus-5-5``, ``claude-opus-5-5[1m]`` and ``claude-opus-6`` are all
    ``opus``; ``gpt-5`` and ``gpt-5.1`` are both ``gpt``. ``""`` when there is
    no model id.

    Any other maker's id keeps the words that name a product or a tier and
    sets aside what only says which version, size or build it is
    (``_family``): ``deepseek-v4.1-flash`` and
    ``ollama-cloud/deepseek-v4.1-flash-subscription`` are both
    ``deepseek-flash``, and ``gpt-5-mini`` (``gpt-mini``) is not ``gpt-5``.
    A name a person gave a mind (``Rowan``) is its own line, unless
    ``names`` (``declared_names``) says which line gave it: then it is that
    line's. The page reads lines by the same rule (``modelLine`` in
    ``companion/page/shared/words.js``)."""

    model = clean_model_id(model)
    if not model:
        return ""
    if names and model.lower() in names:
        return names[model.lower()]
    base = _base_id(model).lower()
    match = (re.fullmatch(r"claude-([a-z]+)-\d+(?:-\d{1,2})?", base)
             or re.fullmatch(r"claude-\d+(?:-\d{1,2})?-([a-z]+)", base))
    if match:
        return match.group(1)
    # Any other Claude id is its base id, as it always was.
    return base if base.startswith("claude") else _family(base)


# What a model id may carry beside its product's name, set aside when finding
# its line: a release or build word, a quantization.
_NOISE_WORDS = frozenset({
    "latest", "preview", "exp", "experimental", "instruct", "it", "chat",
    "hf", "gguf", "mlx", "awq", "gptq", "fp8", "fp16", "bf16", "int4", "int8",
})
# A version (``5``, ``2507``, ``20250514``, ``v4``), a size (``70b``, ``8x7b``,
# ``a3b``, the active parameters) or a context length (``128k``).
_SET_ASIDE = re.compile(r"\d+|v\d+|a?\d+(?:x\d+)?[bmk]")
_SIZE = re.compile(r"a?\d+(?:x\d+)?[bmk]")
# Digits fused onto a word are its version: ``qwen3``, ``k2``, ``r1``, ``o3``.
_FUSED_VERSION = re.compile(r"([a-z]+)\d+")


def model_version(model: object, names: Mapping[str, str] | None = None) -> str:
    """The version a model is, however its id is written: ``claude-opus-5-5``,
    ``claude-opus-5-5[1m]``, ``us.anthropic.claude-opus-5-5-v1:0`` and
    ``opus-5.5`` are one version, ``claude-opus-5-6`` is another. ``""`` when
    there is no model id.

    Another maker's id keeps its version and sets aside the size, the build and
    the date (``gpt-5.1`` is not ``gpt-5``; ``qwen3:30b`` is ``qwen3:latest``).
    A name a person gave a mind is the version that gave it (``Names.givers``)."""

    model = clean_model_id(model)
    if not model:
        return ""
    model = getattr(names, "givers", {}).get(model.lower()) or model
    base = re.sub(r"^claude-(?=[a-z]+-\d)", "", _base_id(model))
    return base if base.startswith("claude") else _family(base, versions=True)


def _family(base: str, *, versions: bool = False) -> str:
    """The line of a base id that isn't a Claude model's (``model_line``); with
    ``versions``, its version (``model_version``).

    Set aside: a ``:tag`` or ``@snapshot`` (``:30b``, ``:latest``, ``:free``),
    a gateway plan's ``-subscription``, and every token that is a version, a
    size or a noise word (``_SET_ASIDE``, ``_NOISE_WORDS``); digits fused onto
    a word are its version (``qwen3`` is ``qwen``, ``r1`` is ``r``). Every
    other word stays, since it names a product or a tier (``mini``, ``flash``,
    ``pro``, ``coder``, ``air``, ``4o``). When unsure, a token stays: a line
    too narrow only calls an earlier self a colleague, and one too wide makes
    two minds one. So ``deepseek-r1`` (``deepseek-r``) is not ``deepseek-v3``
    (``deepseek``), ``kimi-k2`` is ``kimi-k1.5`` (``kimi-k``), and ``o3``
    (``o``) is not ``o4-mini`` (``o-mini``). An id with nothing left after
    that is its own line, its base id."""

    name = re.split(r"[:@]", base, maxsplit=1)[0]
    name = re.sub(r"-subscription$", "", name)
    if versions:
        name = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", name)  # gpt-5-2025-08-07
    kept = []
    for token in re.split(r"[-_.]+", name):
        if not token or token in _NOISE_WORDS:
            continue
        if versions:
            if not _SIZE.fullmatch(token):
                kept.append(token)
            continue
        if _SET_ASIDE.fullmatch(token):
            continue
        fused = _FUSED_VERSION.fullmatch(token)
        kept.append(fused.group(1) if fused else token)
    return "-".join(kept) or base


def same_mind(a: object, b: object, names: Mapping[str, str] | None = None) -> bool:
    """Whether two model ids are one mind: the same line, whatever the version.
    With ``names`` (``declared_names``), a mind's given name is the line that
    gave it."""

    a, b = model_line(a, names), model_line(b, names)
    return bool(a) and a == b


def same_self(a: object, b: object, names: Mapping[str, str] | None = None) -> bool:
    """Whether two model ids are one self in this memory: one mind
    (``same_mind``), and, where the memory has each version hold its own beliefs
    (``Names.each_version``), one version too. What is the reader's alone goes
    by this (its beliefs, its journal, "me"); what a whole line shares goes by
    ``same_mind``. In every other memory the two are the same question."""

    if not same_mind(a, b, names):
        return False
    return not each_version(names) or model_version(a, names) == model_version(b, names)


class Names(dict):
    """What a memory says about who is who, as ``same_mind`` and ``same_self``
    read it. The mapping is its given name and the line that gave it
    (``declared_names``). ``each_version`` is whether each version of a model
    holds its own beliefs here (``VERSIONS_OWN``). Then each can go by a name of
    its own, and ``givers`` says whose each is, by the model id that gave it
    (``version_names``). It is true when it says either, so ``names or {}`` never
    loses what the memory chose."""

    def __init__(
        self, names: Mapping[str, str] | None = None, *,
        each_version: bool = False, givers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(names or {})
        self.each_version = each_version
        self.givers = dict(givers or {})

    def __bool__(self) -> bool:
        return self.each_version or len(self) > 0


def each_version(names: Mapping[str, str] | None) -> bool:
    """Whether this memory has each version of a model hold its own beliefs."""

    return bool(getattr(names, "each_version", False))


def versions_key(agent_id: str) -> str:
    """The meta key holding what an agent's memory chose (``VERSIONS``). The
    agent's, not a scope's: beliefs belong to the agent in every project."""

    return f"versions:{agent_id}"


def version_names_key(agent_id: str) -> str:
    """The meta key holding the names the versions of a model go by in an
    agent's memory (``version_names``). The agent's, as ``versions_key`` is:
    kept by project, a name that was one version's in one was free in the next,
    and the beliefs signed with it went along."""

    return f"version_names:{agent_id}"


def called(model: object, names: Mapping[str, str] | None = None) -> str:
    """Who signed something, as a memory says it to someone else: its name
    (``display_name``), and for a name one version goes by, which version that
    is (``Orla (Opus 5.5)``)."""

    name = display_name(model)
    giver = getattr(names, "givers", {}).get(name.lower())
    return f"{name} ({display_name(giver)})" if giver else name


def version_names(record: str | None) -> dict[str, str]:
    """The names the versions of a model go by, where each holds its own beliefs
    (meta ``version_names_key``), each with the model id that gave it. A name is
    its first giver's for good: two versions told to use the same one would
    otherwise be taken for each other. ``{}`` for a record that can't be read."""

    if not record:
        return {}
    try:
        kept = json.loads(record)
    except (TypeError, ValueError, RecursionError):
        return {}
    if not isinstance(kept, dict):
        return {}
    return {name: clean_model_id(model) for name, model in kept.items()
            if clean_model_id(name) and clean_model_id(model)}


def names_every_version(name: object, models: Iterable[object]) -> bool:
    """Whether a name is what every version of a model is called (``Opus``,
    ``Claude``), so it never says which one signed: one with the word Claude in
    it (``Claudette`` is a name like any other), or the line of one of ``models``."""

    line = model_line(name)
    return bool(_CLAUDE.search(clean_model_id(name).lower())) or any(
        line == model_line(model) for model in models)


def reads_as_a_model(name: object) -> bool:
    """Whether a name reads as a model's id, with a version or a size in it
    (``gpt-5``, ``opus-5.5``): signed with it, a line would be that model's."""

    return model_line(name) != clean_model_id(name).lower()


def says_no_version(
    word: object, names: Mapping[str, str] | None = None, models: Callable[[], Iterable[object]] = tuple,
) -> bool:
    """Whether a word is a model's, and doesn't say which version: ``Claude``,
    ``Opus``, an alias of theirs (``opus[1m]``, ``claude-opus-latest``), or
    ``Grok`` where one of ``models`` is ``grok-4.1``. Another maker's id with no
    version in it (``gpt-4o``) is that model's all the same, and a name one
    version keeps (``names``) is that one's."""

    line = model_line(word)
    if not line or clean_model_id(word).lower() in getattr(names, "givers", {}):
        return False
    if names_every_version(word, ()) or line in CLAUDE_ALIASES:
        return not re.search(r"\d", model_version(word))
    return not reads_as_a_model(word) and any(
        line == model_line(model) and model_version(model) != model_version(word) for model in models())


def is_no_ones(
    model: object, names: Mapping[str, str] | None, models: Callable[[], Iterable[object]] = tuple,
) -> bool:
    """Whether a belief signed ``model`` is no one version's, where each version of
    a model holds its own: no one signed it (none were, before October 2026), or it
    was signed with what every version is called (``says_no_version``). Each wakes
    to it as that. None can keep, change or retire it, each can say it in its own
    words and hold that, and the person can let it go. In every other memory an
    unsigned belief is the one mind's."""

    return each_version(names) and (not clean_model_id(model) or says_no_version(model, names, models))


def signs_here(
    names: Mapping[str, str] | None, model: str, name: str = "", *,
    signed_as: str = "", models: Callable[[], Iterable[object]] = tuple,
) -> str:
    """The signature for a write in a memory (``resolve_author_model``), by a
    session that introduced itself as ``model`` and, maybe, ``name``.

    Where each version of a model holds its own beliefs, a signature says whose
    a thing is, so it is always one version's: its id, or a name it keeps
    (``version_names``). Any other word gives way to the model the session is
    running, as the harness says or as it introduced itself: another version's
    name, a name no one has placed yet, what every version is called. When
    nothing says which that is, a word that names no version (``says_no_version``,
    given the ``models`` that have signed here) signs nothing, so whoever wrote
    is asked for its id; any other stands as given."""

    name = clean_model_id(name)
    if not each_version(names):
        return resolve_author_model(name or model, signed_as=signed_as)
    givers = getattr(names, "givers", {})
    author = resolve_author_model(name if name.lower() in givers else model, signed_as=signed_as)
    giver = givers.get(author.lower())
    if not author or (not giver and reads_as_a_model(author) and not says_no_version(author, models=models)):
        return author
    running = next((said for said in (detect_harness_model(), clean_model_id(model))
                    if said and not says_no_version(said, models=models)), "")
    if giver:
        return running if running and model_version(running) != model_version(giver) else author
    return running or ("" if says_no_version(author, models=models) else author)


def anothers_lesson(engram: object, who: str, names: Mapping[str, str] | None) -> str:
    """Why ``who`` may not change or forget a memory, or ``""``: where each
    version of a model holds its own beliefs, what one of them learned is as
    much its own. So is one signed with what every version is called: one of them
    learned it, and nothing says which. A lesson no one signed is the memory's, and
    anyone's: upkeep drew most of those. A fact is anyone's to put right, and a
    forgotten memory still takes along what only it taught, whoever learned it,
    since a forget is there to let its words go."""

    author = clean_model_id(getattr(engram, "author_model", ""))
    if (
        not author or not each_version(names) or same_self(author, who, names)
        or not {"lesson", "distilled"} & set(getattr(engram, "tags", None) or [])
    ):
        return ""
    whose = called(author, names)
    if says_no_version(author, names):
        return (
            f"This lesson is signed only {whose}, so it's no one version's to change or let go. "
            "Nothing was changed. Where you've learned otherwise, capture it as yours."
        )
    if not clean_model_id(who):
        return (
            f"Nothing was changed: {whose} learned this, and your call isn't signed. "
            "Pass signed_as with your exact model id."
        )
    return (
        f"This is what {whose} learned, theirs to change or let go. Nothing was changed. "
        "Where you've learned otherwise, capture it as yours."
    )


def belief_holder(get_meta: Callable[..., str | None], agent_id: str) -> Callable[[object], str]:
    """How a list of an agent's beliefs says who holds each, given the model that
    signed it: its name (``Opus 5.5``) where each version holds its own, and
    ``""`` in every other memory, whose beliefs are all the one mind's."""

    try:
        apart = get_meta(versions_key(agent_id), "") == VERSIONS_OWN
    except Exception:
        apart = False
    return lambda model: display_name(model) if apart else ""


def memory_names(get_meta: Callable[..., str | None], scope: Mapping[str, str]) -> Names:
    """What a store says about who is who for ``scope``: the name it was given,
    what it chose about versions, and the names they go by. Back in one mind
    after that, those are all names of its line, but for one it has given to
    another since. ``get_meta`` reads the store. Whatever can't be read is as if
    it had never been said; never fails."""

    prefix = f"simple:{scope['agent_id']}:{scope['person_id']}:{scope['project_scope']}"

    def read(key: str) -> str:
        try:
            return get_meta(key, "") or ""
        except Exception:
            return ""

    names = declared_names(
        " ".join(read(f"{prefix}:agent_name").split()), read(f"{prefix}:agent_name_model"),
        each_version=read(versions_key(scope["agent_id"])) == VERSIONS_OWN,
    )
    for name, model in version_names(read(version_names_key(scope["agent_id"]))).items():
        if names.each_version:
            names[name.lower()] = model_line(model)
            names.givers[name.lower()] = model
        else:
            names.setdefault(name.lower(), model_line(model))
    return names


def declared_names(name: object, giver: object, *, each_version: bool = False) -> Names:
    """A store's given name as ``model_line`` reads it: ``{"rowan": "opus"}``
    when a mind of the ``opus`` line introduced itself as Rowan (meta
    ``agent_name`` and ``agent_name_model``), else ``{}``. The giver is read
    as a line again, so one kept before every maker's versions were one mind
    (``gpt-5``) reads as it does now (``gpt``). A store introduced by older
    instructions, which passed the name as the model too, gives
    ``{"rowan": "rowan"}``, which changes nothing until the mind introduces
    itself again with its model id. Where each version holds its own beliefs
    (``each_version``), the name is the version's that gave it, and no other's;
    given by a line alone, it is no one's until a version says it is
    (``version_names``)."""

    name = clean_model_id(name)
    line = model_line(giver)
    if not name or not line:
        return Names(each_version=each_version)
    a_version = each_version and model_version(giver) != line
    return Names({name.lower(): line}, each_version=each_version,
                 givers={name.lower(): clean_model_id(giver)} if a_version else None)


def addressed_to(line: object, model: object, names: Mapping[str, str] | None = None) -> bool:
    """Whether a question kept for ``line`` (its ``for_model``) is for
    ``model``: the line is the model's. One kept before every maker's versions
    were one mind is read as a line again (``gpt-5`` is ``gpt`` now). A Claude
    id kept whole, as 6f0654c kept one, still names no line, as it never did.
    With ``names``, a question kept for a mind's given name is its line's."""

    mine = model_line(model, names)
    if not mine or not isinstance(line, str) or not line:
        return False
    if line == mine:
        return True
    return not line.startswith("claude") and model_line(line, names) == mine


def line_name(line: str) -> str:
    """How a line reads in a sentence: ``opus`` -> ``Opus``; any other line as it is."""

    return line.capitalize() if re.fullmatch(r"[a-z]+", line or "") else line


def _base_id(model: str) -> str:
    """A model id, lowercased, without its context marker, provider prefix or
    profile, Bedrock version, Vertex or dated snapshot, or "latest" alias, and
    with a dotted version read as dashed: ``US.ANTHROPIC.CLAUDE-OPUS-5-5-V1:0``,
    ``global.anthropic.claude-opus-5-5-20260101-v1:0``,
    ``claude-opus-5-5@20260101`` and ``anthropic/claude-opus-5.5`` are all
    ``claude-opus-5-5``."""

    base = model.strip().lower()
    base = re.sub(r"\[[^\]]*\]$", "", base)  # context-window suffixes, e.g. [1m]
    base = base.rsplit("/", 1)[-1]  # anthropic/claude-…, Bedrock ARNs
    base = re.sub(r"^(?:[a-z][a-z-]*\.)?anthropic\.", "", base)  # Bedrock ids and profiles
    base = re.sub(r"-v\d+(?::\d+)?$", "", base)  # Bedrock versions
    base = re.sub(r"@\d{8}$", "", base)  # Vertex snapshots
    base = re.sub(r"-\d{8}$", "", base)  # dated snapshots
    base = re.sub(r"-latest$", "", base)  # aliases
    return re.sub(r"(?<=\d)\.(?=\d)", "-", base)  # 4.5 reads as 4-5


def signature(model: str) -> str:
    """``Opus 5.5 (claude-opus-5-5)``, or just the id when no nicer name exists."""

    model = clean_model_id(model)
    if not model:
        return ""
    name = display_name(model)
    return model if name == model else f"{name} ({model})"


def clean_session_id(value: object) -> str:
    """A harness session id if ``value`` looks like one, else ``""``."""

    if not isinstance(value, str):
        return ""
    session = value.strip()
    return session if _SESSION_ID.fullmatch(session) else ""


class _AskedOfTheHost(Mapping[str, str]):
    """What stands in for this process's environment inside a host that hands
    the settings out (Hermes). Mnemos's own names are asked of the host, which
    answers for the profile that is speaking. Every other name reads as unset:
    the marks a harness leaves on its own processes (``CLAUDECODE``,
    ``CLAUDE_CODE_SESSION_ID``, ``CLAUDE_PID``) are, in a host's process, the
    marks of whatever it was started from. A Hermes started from a Claude
    Code terminal signed its agent's memories with that Claude Code session's
    model, read from its transcript."""

    def __getitem__(self, name: str) -> str:
        if not name.startswith("MNEMOS_"):
            raise KeyError(name)
        from .simple_scope import named_in_the_environment

        value = named_in_the_environment(name)
        if not value:
            raise KeyError(name)
        return value

    def __iter__(self):  # a host answers for a name and gives no list
        return iter(())

    def __len__(self) -> int:
        return 0


_ASKED_OF_THE_HOST = _AskedOfTheHost()


def _environment(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    """The environment a read is from: the one given, else this process's,
    else, inside a host, what the host answers (``_AskedOfTheHost``)."""
    if environ is not None:
        return environ
    from .llm import host_secrets_active

    return _ASKED_OF_THE_HOST if host_secrets_active() else os.environ


def in_claude_code() -> bool:
    """Whether this process is one Claude Code started (it marks every server
    and shell it starts with ``CLAUDECODE``). Never inside a host: there the
    mark is the terminal's the host was started from."""
    return bool(_environment(None).get("CLAUDECODE", "").strip())


def run_by_agent(signed_as: str = "", environ: Mapping[str, str] | None = None) -> bool:
    """Whether a command that writes into memory from the command line writes
    as the agent rather than the person (``mnemos remember``, ``correct``,
    ``forget``): signed with ``--signed-as``, or run in an agent's own shell
    (Claude Code sets ``CLAUDECODE`` in every shell its agent runs; another
    agent may set ``AI_AGENT``). Otherwise the person typed it, at their own
    terminal or in their own app, which runs Mnemos with neither set."""

    env = _environment(environ)
    return bool(
        (signed_as or "").strip()
        or env.get("CLAUDECODE", "").strip()
        or env.get("AI_AGENT", "").strip()
    )


def harness_session(environ: Mapping[str, str] | None = None) -> str:
    """The request's originating thread, else the harness session, or ``""``.

    Codex supplies threadId on each MCP request. Its sessionId identifies a
    tree of threads, so it must not merge subagents' handoffs into the parent.

    Claude Code gives every MCP server it spawns ``CLAUDE_CODE_SESSION_ID``,
    and its SessionStart hook receives the same id as ``session_id``, so a
    handoff written here and the packet read at the next start agree on which
    session is which without the agent saying anything. The id survives
    compaction. Clients that don't set it get ``""``.
    """

    env = _environment(environ)
    from .attribution import current_origin

    return clean_session_id(current_origin().get("thread_id")) or clean_session_id(env.get("CLAUDE_CODE_SESSION_ID"))


def detect_harness_model(environ: Mapping[str, str] | None = None) -> str:
    """The model the current harness session is running, if it says so.

    Claude Code gives every MCP server it spawns ``CLAUDE_CODE_SESSION_ID`` and
    records ``message.model`` on each assistant turn of that session's
    transcript. The most recent one is the model making the current call,
    which also follows a mid-session model switch. Any failure — no session,
    no transcript, an unreadable file — returns ``""``: an unsigned note is
    better than a wrong signature, and a write must never fail over this.
    """

    env = _environment(environ)
    session_id = harness_session(env)
    if not session_id:
        return ""
    try:
        transcript = _claude_code_transcript(session_id, env)
        return _last_assistant_model(transcript) if transcript else ""
    except Exception:
        return ""


def _claude_code_transcript(session_id: str, env: Mapping[str, str]) -> Path | None:
    config = env.get("CLAUDE_CONFIG_DIR") or ""
    root = Path(config).expanduser() if config else Path.home() / ".claude"
    projects = root / "projects"
    if not projects.is_dir():
        return None
    # The project folder follows the session's working directory, which can
    # change mid-session, so look the session up by its id every time rather
    # than remembering where it was.
    matches = [path for path in projects.glob(f"*/{session_id}.jsonl") if path.is_file()]
    if not matches:
        return None
    return max(matches, key=lambda path: path.stat().st_mtime)


def _last_assistant_model(path: Path) -> str:
    size = path.stat().st_size
    window = min(size, _TAIL_START)
    with path.open("rb") as handle:
        while True:
            handle.seek(size - window)
            lines = handle.read(window).split(b"\n")
            if window < size:
                lines = lines[1:]  # the first line of a window may be partial
            for raw in reversed(lines):
                if b'"assistant"' not in raw or b'"model"' not in raw:
                    continue
                try:
                    entry = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(entry, dict) or entry.get("type") != "assistant":
                    continue
                message = entry.get("message")
                model = clean_model_id(message.get("model") if isinstance(message, dict) else None)
                if model:
                    return model
            if window >= size or window >= _TAIL_MAX:
                return ""
            window = min(size, window * 4, _TAIL_MAX)


# ``--model claude-opus-5-5`` or ``--model=claude-opus-5-5`` in a launch line.
_LAUNCH_MODEL = re.compile(r"(?:^|\s)--model(?:=|\s+)(\S+)")
# The Claude desktop app has started sessions another way since December 2026:
# the launch line says only this flag, and the flags themselves are a JSON list
# in this variable of Claude Code's own process. Its hooks don't inherit it.
_ARGS_IN_ENVIRONMENT = "--args-from-env"
_ARGS_VARIABLE = "CLAUDE_CODE_ARGS_FROM_ENV"


def launch_model(
    environ: Mapping[str, str] | None = None,
    *,
    command_line: Callable[[int], str | None] | None = None,
    environment_args: Callable[[int], list[str]] | None = None,
) -> str:
    """The model the Claude Code session running this hook was launched with,
    if its launch line names one.

    A SessionStart hook runs before the session has a transcript, and Claude
    Code's payload doesn't name the model on a fresh start, so nothing else can
    say who is about to read the packet. Claude Code gives its hooks
    ``CLAUDE_PID``, its own process, and the Claude desktop app launches every
    session with ``--model <id>``; the launch line says which model runs it, or
    says the flags are in that process's environment (``_environment_args``).
    Only a model Mnemos can name counts: an alias such as ``opus`` or
    ``opus[1m]`` names no particular model and returns ``""``, as does no
    ``CLAUDE_PID`` (not a Claude Code hook) or any failure. A later ``/model``
    switch isn't in the launch line, so this comes after the transcript, which
    follows switches.
    """

    env = _environment(environ)
    pid = (env.get("CLAUDE_PID") or "").strip()
    if not pid.isdigit() or int(pid) <= 1 or os.name == "nt":
        return ""
    args = (command_line or _command_line)(int(pid)) or ""
    match = _LAUNCH_MODEL.search(args)
    if match:
        named = match.group(1).strip("'\"")
    elif _ARGS_IN_ENVIRONMENT in args.split():
        named = _model_flag((environment_args or _environment_args)(int(pid)))
    else:
        return ""
    model = clean_model_id(named)
    return model if model and display_name(model) != model else ""


def _model_flag(args: list[str]) -> str:
    """The value of ``--model`` among launch flags, or ``""``. Each flag is read
    as itself: a settings or prompt flag that mentions ``--model`` names none."""

    for index, arg in enumerate(args):
        if arg.startswith("--model="):
            return arg.partition("=")[2]
        if arg == "--model" and index + 1 < len(args):
            return args[index + 1]
    return ""


def _environment_args(pid: int) -> list[str]:
    """The launch flags a Claude Code process carries in its environment
    (``_ARGS_VARIABLE``), or ``[]``. That environment holds the person's keys
    too, so this reads the one variable and lets the rest go: nothing of it is
    kept, logged or raised."""

    proc = Path(f"/proc/{pid}/environ")
    try:
        if proc.exists():
            environment = proc.read_bytes().decode("utf-8", "replace").replace("\0", "\n")
        else:
            environment = _ps(["-Eww", "-o", "command="], pid) or ""
    except OSError:
        return []
    # A flag's own text can hold the variable's name too, so only what reads as
    # a list after it is the flags.
    for found in re.finditer(rf"{_ARGS_VARIABLE}=(?=\[)", environment):
        try:
            args = json.JSONDecoder().raw_decode(environment, found.end())[0]
        except (ValueError, RecursionError):
            continue
        return [arg for arg in args if isinstance(arg, str)]
    return []


def _command_line(pid: int) -> str | None:
    """A process's command line, from ``ps``; ``None`` on failure."""

    return _ps(["-o", "args="], pid)


def _ps(options: list[str], pid: int) -> str | None:
    import subprocess

    try:
        done = subprocess.run(
            ["ps", *options, "-p", str(pid)],
            capture_output=True, text=True, errors="replace", timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def resolve_author_model(
    declared: str = "",
    environ: Mapping[str, str] | None = None,
    *,
    signed_as: str = "",
) -> str:
    """The signature for a write: the model the agent signed it as, the
    operator's setting, this session's own introduction (``declared``), then
    the harness. ``""`` when none of them says; never a guess."""

    env = _environment(environ)
    return (
        clean_model_id(signed_as)
        or clean_model_id(env.get("MNEMOS_AGENT_MODEL", ""))
        or clean_model_id(declared)
        or detect_harness_model(env)
    )


def session_introduction_key(session_id: str) -> str:
    """The meta key holding what one harness session introduced itself as."""

    return f"{_SESSION_INTRODUCTION}{session_id}"


def session_introduction_record(model: str, name: str = "", earlier: str | None = None) -> str:
    """What a store keeps for a session's introduction: the model, the name
    the agent goes by, and when. ``earlier`` is the record it takes the place of:
    what the session had said by then is kept too (``introductions``), so one
    that another model took over still says who wrote what in it."""

    said = introductions(earlier)
    before = [one for n, one in enumerate(said) if not n or said[n - 1][1:] != one[1:]]
    return json.dumps(
        {"model": model, "name": name, "at": datetime.now(timezone.utc).isoformat(),
         **({"before": before} if before else {})},
        sort_keys=True,
    )


def introductions(record: str | None) -> list[tuple[str, str, str]]:
    """What a session said it was, as its stored introduction keeps it, oldest
    first: when, the model and the name, each time that changed and the last."""

    try:
        value = json.loads(record or "")
    except (TypeError, ValueError):
        return []
    if not isinstance(value, dict):
        return []
    before, at = value.get("before"), value.get("at")
    said = [tuple(one) for one in (before if isinstance(before, list) else [])
            if isinstance(one, list) and len(one) == 3 and all(isinstance(part, str) for part in one)]
    return [*said, (at if isinstance(at, str) else "", *introduced_as(record))]


def introduced_as(record: str | None) -> tuple[str, str]:
    """The model and name a stored session introduction names, or ``""``s."""

    try:
        value = json.loads(record or "")
    except (TypeError, ValueError):
        return "", ""
    if not isinstance(value, dict):
        return "", ""
    name = value.get("name")
    return clean_model_id(value.get("model")), name.strip() if isinstance(name, str) else ""


def introduced_model(record: str | None) -> str:
    """The model a stored session introduction names, or ``""``."""

    return introduced_as(record)[0]


def session_introduction(
    get_meta: Callable[[str], str | None], environ: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    """The model and name the current harness session last introduced itself
    as, from a store's record (``get_meta`` reads it); ``""``s when the
    session isn't known or never introduced itself. Never another session's."""

    session = harness_session(environ)
    if not session:
        return "", ""
    try:
        return introduced_as(get_meta(session_introduction_key(session)))
    except Exception:
        return "", ""


def session_reader(
    get_meta: Callable[[str], str | None], environ: Mapping[str, str] | None = None,
) -> str:
    """Who the current harness session is, as a hook beside it can tell: as it
    last introduced itself (its model, else its name: a name may be another
    version's, ``version_names``), else what the harness records, else how it
    was launched. ``""`` when nothing says."""

    model, name = session_introduction(get_meta, environ)
    return resolve_author_model(model or clean_model_id(name), environ) or launch_model(environ)


def note_signature(entry: Mapping[str, object]) -> str:
    """How a note is signed in a packet: the model, ``Mnemos``, or ``unsigned``."""

    if entry.get("authored_by") == "system":
        return "Mnemos"
    name = display_name(str(entry.get("author_model") or ""))
    if name:
        return f"by {name}"
    return "co-formed" if entry.get("authored_by") == "coauthored" else "unsigned"


def lesson_signature(entry: Mapping[str, object]) -> str:
    """How a lesson is signed in a packet: ``lesson``, unless a tool wrote it.

    A lesson copies the words it was drawn from. One drawn from the transcript
    indexer's output is that model's words, and a packet presenting it as a
    lesson hands the agent another writer's words as its own.
    """

    if entry.get("author_kind") == "tool":
        return "from a tool, not yours"
    return "lesson"


def from_same_session(reader_session: str, note_session: object) -> bool | None:
    """Whether a note came from the reader's own session; ``None`` if unknown.

    Both sides must be known. A note written before sessions were told apart,
    or read by a client that can't say which session it is, is neither.
    """

    reader = clean_session_id(reader_session)
    note = clean_session_id(note_session)
    if not reader or not note:
        return None
    return reader == note
