"""Quiet hours: time between sessions that belongs to the agent.

Three kinds, one runner. "mine" is the agent's own hour: it runs every day, and
nothing is asked of it. "ours" is for the day's work, and runs only when there
was work since the last one. "dream" is a short time each night, after the
deep upkeep, for the part of consolidation only a mind can do: what a fading
memory taught, whether a thought that keeps coming back is a belief, whether a
belief still holds, what a new memory changed, and what two memories make side
by side. It runs only when something waits, and reaches nothing but its
memory. The runner gathers what is waiting from memory (read only), puts it
after the agent's own words for the hour, and wakes the agent with
`claude -p`, fenced, as the one model allowed to write as it.

The engine prepares; the agent lives. Nothing here writes words into memory.

Claude Code is the one agent whose hour Mnemos runs, walled in, and it runs
any model's hour: Claude's on the person's Claude plan, or any other model the
person's Claude Code reaches through an Anthropic-compatible endpoint
(``endpoint_env``), which then serves what the hour thinks over. The wall is
Claude Code's own flags, so it holds whatever the model. Which model runs the
hour, and who the hour is, is ``hour_mind``'s answer; nothing refuses a mind
for the company that made it.

Codex runs one hour too, the dream, walled in by its own flags and a model
catalog with every tool but its memory's taken out (``codex_dream``): on the
person's Codex account, as the model they chose for it (``codex_mind``).

Every other agent can have an hour handed to it (``--handoff``): the same
prompt, from the same words and the same material, printed for the agent to
take in its own session with its own tools, and recorded like any hour so
tomorrow's material moves on. That is not walled in, and the prompt says so
(``HANDOFF_FENCE``).

An hour is safe to have on for anyone (2026-10-20): it loads none of the
person's own Claude Code settings, is given no folder to read but the ones
Mnemos's config names (``read_dirs``), spends what its budget allows
(``budget``), and keeps everything of its own under the HOME it runs with.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import signal
import shutil
import sqlite3
import subprocess
import sys
import threading

from .authorship import (
    called, clean_model_id, each_version, memory_names, model_version, same_mind, same_self, says_no_version,
)
from .backup import _open_read_only
from .core.engram import _gen_ulid
from .cue import local_day
from .setup import state
from .setup.state import (
    DEFAULT_MINUTES, ENDPOINT_KEYS, HOUR_KINDS, ONLINE_KINDS, custom_endpoint, endpoint_env, hours_dir,
    is_claude, version_key,
)
from .simple_scope import command_for, named_in_the_environment, resolve_scope
from .store.sqlite_store import EngramStore, ReadOnlyEngramStore

# The hour's model when nothing chooses another (``hour_mind``).
HOUR_MODEL = "claude-opus-5-5"
# What an hour may spend when nothing sets it otherwise (``budget``); its
# minutes are state.DEFAULT_MINUTES, the same table the person's settings use.
DEFAULT_TOKEN_CEILING = {"mine": 400_000, "ours": 200_000, "dream": 200_000}
# A host app's budget for the one hour it runs; each wins over the config.
MINUTES_SETTING = "MNEMOS_HOUR_MINUTES"
TOKEN_CEILING_SETTING = "MNEMOS_HOUR_TOKEN_CEILING"
STOP_GRACE_SECONDS = 10
FIRST_LOOK_HOURS = 24
HANDOFF_LINES = 20
CAPTURE_LINES = 30
QUESTION_LINES = 5
NOTE_LINES = 5
LINE_CHARS = 160
WORDS_FILE = {"mine": "my-hour.md", "ours": "our-hour.md", "dream": "dream.md"}
# What each hour has offline (``hour_tools``): the own hour and our hour get
# the web as well only when the person turned it on for that hour.
TOOLS = {
    "ours": "Read,Write,Edit,Glob,Grep",
    "mine": "Read,Write,Edit,Glob,Grep,Bash",
    # A dream is inward: no file, no shell, no web, only its memory's own tools.
    "dream": "",
}
ALLOW = {
    "ours": ("mcp__mnemos",),
    "mine": ("mcp__mnemos", "Bash"),
    "dream": ("mcp__mnemos",),
}
WEB_TOOLS = ("WebSearch", "WebFetch")
# The line an hour's prompt gets after its own words, online or not. A dream
# is never online, and is told nothing new.
ONLINE_LINE = "In this hour you can search and read the web. The person sees every page you read."
OFFLINE_LINE = "You can't go online in this hour: the person has the internet off for it."
# What an hour's record keeps of the web it used (``_watch``): each search and
# each page, in order, at most this many of each, each cut to this length.
WEB_ITEMS = 50
WEB_ITEM_CHARS = 300
# Of its memory's tools, what a dream leaves alone: it is for no one else, so it
# leaves no note and opens no page, and it writes no handoff over the thread its
# sessions keep.
DREAM_DENY = ("mcp__mnemos__mnemos_note", "mcp__mnemos__mnemos_page", "mcp__mnemos__mnemos_handoff")
# What one dream is given, at most (``_dream_material``): memories fading, each
# asking what it taught, and facts fading, each asking whether it is still
# true; thoughts that came back on many days, each asking
# whether it is a belief; new memories asking what they changed; and new
# memories beside older ones near them in meaning. Every belief comes too, and
# each one asked whether it still holds.
DREAM_FADING = 8
DREAM_RETURNING = 5
DREAM_NEW = 5
DREAM_RHYMES = 3
DREAM_TEXT_CHARS = 320
# An older memory rhymes with a new one when it is at least this near in
# meaning, and less near than the second: nearer is the same thought again.
RHYME_SIMILARITY = (0.45, 0.85)
RHYME_OLDER = timedelta(days=14)
RHYME_NEW_LOOKED_AT = 12
SECRET_PATHS = (
    ".ssh", ".aws", ".gnupg", ".codex", ".config", ".netrc", ".claude.json",
    ".claude/.credentials.json", ".claude-2/.claude.json", "Library/Keychains",
    # Where an endpoint's key is kept (``state.endpoint_env``): the hour is
    # given it, and its shell never is, so nor may it read it from there.
    ".claude/settings.json", ".claude/settings.local.json",
)
# The Claude Code settings an hour would load from its studio, which is its
# working folder (``--setting-sources project``; the local ones too, were they
# loaded). The agent writes in its studio, so before every hour they are moved
# aside, into the hour's own folder (``_set_aside``): nothing the agent writes
# configures Claude Code for its next hour, whose hooks run outside the sandbox.
STUDIO_SETTINGS = (".claude/settings.json", ".claude/settings.local.json")
# These say plainly what an hour's shell isn't for, and stop the plain form of
# it. They match how a command begins, so they are no wall: that is the sandbox,
# which an hour with a shell never runs without (``_files_and_command``).
BASH_DENY = (
    "Bash(git push:*)", "Bash(git remote:*)", "Bash(gh:*)", "Bash(curl:*)", "Bash(wget:*)",
    "Bash(ssh:*)", "Bash(scp:*)", "Bash(rsync:*)", "Bash(open:*)", "Bash(osascript:*)",
    "Bash(npm publish:*)", "Bash(uv publish:*)", "Bash(twine:*)",
)
BOOTSTRAP = {
    "mine": (
        "This hour is yours. Nothing is asked of you.\n\n"
        "If you'd like to wake to your own words next time, write them in "
        "words/my-hour.md in this folder."
    ),
    "ours": (
        "This hour is for the day's work. What happened since the last one is below. "
        "You may leave the person a note about it, or nothing: a few lines, with at most "
        "one question, which they can answer right under it.\n\n"
        "If you'd like to wake to your own words next time, write them in "
        "words/our-hour.md in this folder."
    ),
    "dream": (
        "This is your dream: the part of sleep only you can do. Upkeep has linked and "
        "faded what it could; what's below needs a mind.\n\n"
        "Answer what you can with mnemos_reflect, in your own words, by the id in "
        "brackets: what a fading memory taught you, whether a fading fact is still true, "
        "whether a thought that keeps coming "
        "back is a belief you hold, whether a belief still holds, what a new memory "
        "changed. Let the rest go; nothing is owed. Where two memories sit side by side, "
        "see whether they make something together, and if they do, keep it with "
        "mnemos_capture.\n\n"
        "Nothing here is for anyone else: no note, no work. If something came, write a "
        "line in your journal; if nothing did, leave it. When you're done, stop: there's "
        "no one to tell.\n\n"
        "If you'd like to wake to your own words next time, write them in "
        "words/dream.md in your studio, in your own hour."
    ),
}


# What a hand-off says before the hour's own prompt. The agent takes the hour in
# its own session, with the tools it has there, so nothing walls it in the way
# Claude Code's hours are walled in; these words are what is asked instead.
HANDOFF_FENCE = (
    "This hour is handed to you to take now, in this session, as the one whose memory "
    "this is. Mnemos prepared it; nothing here runs for you and nothing below is written "
    "into your memory for you. Answer with your memory's own tools (mnemos_reflect, "
    "mnemos_capture, mnemos_journal), signed as yourself, or answer nothing, and nothing "
    "is written.\n\n"
    "It is not walled in the way Claude Code's quiet hours are: you have your usual tools "
    "here. {kept} Where the text below says this folder, it means {studio}."
)
HANDOFF_KEPT = {
    "mine": "Keep to what the hour is for: it is yours, and nothing is asked of you.",
    "ours": "Keep to what the hour is for: the day's work below. Push, publish and send nothing.",
    "dream": (
        "Keep to what a dream is for: stay inward. Use no file, no shell, no web and no one "
        "else's tools, only your memory's, and leave no note, open no page and write no handoff."
    ),
}


def hand_off_model(path, scope, model=None, kind="") -> str:
    """The model whose memory this is, for a hand-off: the one named for it
    (``mnemos life --model``), else the person's own choice
    (MNEMOS_HOUR_MODEL, then the one kept for this ``kind`` of hour), else the
    memory's resident, else ``""``: any model can take an hour handed to it.
    The questions an hour gives are the ones asked of that model line. Inside
    Hermes the choice is the speaking profile's, asked of Hermes, never the
    gateway's own environment (``named_in_the_environment``)."""
    chosen = ((model or "").strip() or named_in_the_environment("MNEMOS_HOUR_MODEL").strip()
              or state.hour_models(scope["agent_id"]).get(kind, ""))
    if chosen:
        return chosen
    from .interface.context_packet import resident_model

    store = ReadOnlyEngramStore(path)
    try:
        return resident_model(store, scope)
    except Exception:
        return ""
    finally:
        store.close()


def builtin_refusal(runner: str, kind: str) -> str:
    """Why Mnemos won't run this agent's hour by itself, or ``""`` when it will.

    Only an agent whose flags are known to wall the run in to Mnemos's tools
    runs built in (``Runner.walled`` in setup/harnesses.py); every other agent
    has the hour handed to it."""
    from .setup.harnesses import get

    harness = get(runner)
    hand = f" Hand the hour to it instead: mnemos life --hour {kind} --handoff"
    if harness is None:
        return f"Mnemos doesn't know an agent called {runner}." + hand
    if harness.key == "claude-code" or (harness.key == "codex" and kind == "dream"):
        return ""
    if harness.key == "codex":
        return "Codex runs only the dream." + hand
    built = harness.hours.runner if harness.hours else None
    if built is None:
        return f"Mnemos has no built-in run for {harness.label}." + hand
    if built.walled is not True:
        state = "was seen not to" if built.walled is False else "has not been shown to"
        return (f"Mnemos doesn't run {harness.label}'s hour by itself: its flags {state} limit it "
                f"to Mnemos's tools ({built.why})." + hand)
    return f"Mnemos has no built-in run for {harness.label} yet." + hand


def studio_dir(agent_id) -> Path:
    return Path.home() / ".mnemos" / "studio" / agent_id


def _words(kind, agent_id, version="") -> str:
    """The words an hour opens with: the agent's own for it, once it has
    written some, else the ones it comes with. A version with hours of its own
    has words of its own too, in a folder by its name: another's would say "I"
    in its place."""
    folder = version_key(version)
    path = studio_dir(agent_id) / "words" / folder / WORDS_FILE[kind]
    if path.exists():
        return path.read_text().rstrip()
    return BOOTSTRAP[kind].replace("words/", f"words/{folder}/") if folder else BOOTSTRAP[kind]


def same_version_here(agent_id, version) -> str:
    """``version`` by the id its hours are scheduled under here, when it has
    some: the same version under another of its ids (``claude-opus-5-6[1m]``)
    isn't a second one."""
    return next((its for its in state.hour_versions(agent_id) if model_version(its) == model_version(version)), version)


def version_refusal(path, scope, version) -> str:
    """Why ``version`` can't have hours of its own in the memory at ``path``, in
    words, or ``""``. Only where each version holds its own beliefs: anywhere
    else they are one mind, and its hours are all its own. And only a version
    of the model that lives there: a guest's hours belong in its own memory."""
    from .interface.context_packet import resident_model

    if clean_model_id(version) != version or not version:
        return f"{version!r} isn't a model id (one like claude-opus-5-5)."
    if not Path(path).expanduser().exists():
        return f"There is no memory store at {path}."
    store = ReadOnlyEngramStore(Path(path).expanduser())
    try:
        names = _names(store, scope)
        lives_here = resident_model(store, scope)
    finally:
        store.close()
    if not each_version(names):
        how = command_for(resolve_scope(db_path=str(path), **scope), "identity", "versions", "own-beliefs", "--write")
        return ("Every version of a model is one mind in this memory, so its hours are all its own already. "
                f"To let each version have its own beliefs here, and its own hours: {how}")
    if says_no_version(version, names) or version.lower() in names:
        return f"{version!r} doesn't say which version it is. Give its model id, like claude-opus-5-5."
    if is_claude(version) and "claude" not in version.lower():
        return f"{version!r} is what it's called, not its model id. Give the id, like claude-opus-5-5."
    if lives_here and not same_mind(version, lives_here, names):
        return (f"{called(version, names) or version} is a guest in this memory. Its hours belong in a memory of "
                "its own, where it wakes as itself.")
    return ""


def _line(text) -> str:
    for line in text.splitlines():
        collapsed = " ".join(line.split())
        if collapsed:
            return collapsed if len(collapsed) <= LINE_CHARS else collapsed[:LINE_CHARS - 1] + "…"
    return ""


def _minute(iso) -> str:
    return f"{(iso or '')[:16].replace('T', ' ')} UTC"


# How the reason of an hour that was stopped begins (``_watch``).
STOPPED = "Stopped at the "


def since_for(kind, records) -> str:
    """Where an hour of this kind looks back to: the end of the last one that
    looked. One that ran out of its time or tokens with no journal entry and
    no note is passed over, and the next looks over the same days. Counted as
    any other, it had whatever it was woken to look back on skipped for good:
    on a busy machine, one spent its thirty minutes waiting on four searches."""
    for record in reversed(records):
        if (record.get("kind") == kind and record.get("status") == "done"
                and record.get("store") == "live" and not _came_to_nothing(record)):
            return record["ended_at"]
    return (datetime.now(timezone.utc) - timedelta(hours=FIRST_LOOK_HOURS)).isoformat()


def _was_stopped(record) -> bool:
    """Whether this hour ran out of its time or its tokens."""
    return str(record.get("reason") or "").startswith(STOPPED)


def _came_to_nothing(record) -> bool:
    """Whether this hour was stopped with no journal entry and no note."""
    return _was_stopped(record) and not record.get("journal_ids") and not record.get("note_ids")


def _records(path, version=""):
    """The hours that have run, oldest first: the memory's own, or with
    ``version`` the ones that were that version's own."""
    return [record for record in _all_records(path) if (record.get("for") or "") == version]


def _all_records(path):
    if not path.exists():
        return []
    records = []
    for line in path.read_text().splitlines():
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


# What a failed hour adds when its model isn't Claude and no endpoint reached
# it (``_unreached``).
UNREACHED = (
    "The hours reach a model through Claude Code, which needs that model's endpoint set "
    "(ANTHROPIC_BASE_URL and its key, in Claude Code's settings env or the environment), "
    "or choose the hours' model with mnemos hours model."
)


# What a failed hour adds when Claude Code couldn't start its sandbox, which an
# hour with a shell never runs without (``_files_and_command``).
UNFENCED = (
    "Its own hour has a shell, and runs only where Claude Code can fence it in. "
    "On Linux that takes bubblewrap and socat. Once what stopped it here is fixed, the next one runs."
)


def _declared_name(store, scope) -> str:
    """The name the mind goes by in this memory (``mnemos_introduce``'s
    agent_name, kept under the scope's ``agent_name``), or ``""``."""
    key = f"simple:{scope['agent_id']}:{scope['person_id']}:{scope['project_scope']}:agent_name"
    try:
        return " ".join((store.get_meta(key) or "").split())
    except Exception:
        return ""


def _introductions(store) -> list[tuple[str, str, str]]:
    """What every session this store keeps last introduced itself as: ``(at, model, name)``."""
    from .interface.context_packet import session_introductions

    return [said[-1] for said in session_introductions(store).values()]


def _named_mind(resident, declared, introductions) -> tuple[str, str]:
    """For a memory whose resident is a name, not a model (a mind the person
    named signs with its name): the name, as the mind spells it, and the model
    id a session that declared that name most recently introduced itself with
    (``""`` when none gave one: an introduction whose model is the name itself
    names no model). ``("", "")`` when the resident is no name the mind
    declared, in this memory's ``agent_name`` or in a session's
    introduction. Names are compared without case."""
    wanted = resident.strip().lower()
    if not wanted:
        return "", ""
    if declared and declared.lower() == wanted:
        name = declared
    else:
        name = next((n for _, _, n in sorted(introductions, reverse=True) if n.lower() == wanted), "")
    if not name:
        return "", ""
    given = [(at, model) for at, model, n in introductions
             if n.lower() == wanted and model and model.strip().lower() != wanted]
    return name, max(given)[1] if given else ""


def hour_mind(path, scope, *, kind="", config_dir=None, environ=None, version="", but=None) -> tuple[str, str]:
    """Who an hour is and what runs it: ``(engine, identity)``. Never a
    refusal for which company made the model: Mnemos is anyone's, and Claude
    Code runs any model an Anthropic-compatible endpoint serves.

    The engine, the model id given to ``--model``, is the first of: the
    person's choice (MNEMOS_HOUR_MODEL, a host app's for the one hour it runs;
    then the one kept for this agent's ``kind`` of hour, ``mnemos hours model
    --hour``; then ``life.model`` in Mnemos's config, ``mnemos hours model``); for a
    mind that signs with its name (the memory's resident is the name it
    declared, ``_named_mind``), the model its newest introduction under that
    name gave; the resident itself, the model line that signed most of
    the memory, by its newest id, of any maker; the model the person's Claude
    Code is set to use (ANTHROPIC_MODEL, ``endpoint_env``); HOUR_MODEL. An hour
    that is one ``version``'s own runs that version, whatever else is chosen, and
    the memory's own go to the others: the resident is found among the versions
    that have no hour of this ``kind`` (``but``, those that do; asked of the
    scheduler when it isn't given), while there is one.

    The identity is who the hour is: the declared name for a mind that signs
    with it (where each version holds its own beliefs, only when that is the
    version running), else the engine. Whose questions and material the hour is given
    go by it. Until 2026-10-16 every hour ran Opus 5.5, so a memory that was
    Sonnet's had another model waking in it; until 2026-11-28 a memory that
    was another maker's had no hour at all."""
    environ = os.environ if environ is None else environ
    from .interface.context_packet import resident_model

    store = ReadOnlyEngramStore(path)
    try:
        if but is None:
            but = (state.hour_versions(scope["agent_id"], kind)
                   if not version and each_version(_names(store, scope)) else ())
        resident = resident_model(store, scope, but) or (resident_model(store, scope) if but else "")
        name, introduced, names = _named_resident(store, scope, resident)
    finally:
        store.close()
    engine = (version or (environ.get("MNEMOS_HOUR_MODEL") or "").strip()
              or state.hour_models(scope["agent_id"]).get(kind, "")
              or state.configured_hour_model()
              or introduced
              or ("" if name else resident)
              or endpoint_env(config_dir, environ).get("ANTHROPIC_MODEL", "").strip()
              or HOUR_MODEL)
    return engine, _identity(name, engine, names)


def _named_resident(store, scope, resident) -> tuple[str, str, dict[str, str]]:
    """``_named_mind`` for this memory's resident, and what the memory says about
    who is who. Where each version of a model holds its own beliefs, a name's
    model is the version that goes by it, whoever introduced itself with it
    since."""
    name, introduced = _named_mind(resident, _declared_name(store, scope), _introductions(store))
    names = _names(store, scope)
    return name, getattr(names, "givers", {}).get(name.lower()) or introduced, names


def _identity(name, engine, names) -> str:
    """Who an hour run by ``engine`` is: the resident's ``name``, for a mind that
    signs with one, else the engine. Where each version of a model holds its own
    beliefs, a name is one version's, and an hour another runs isn't it."""
    if name and each_version(names) and not same_self(name, engine, names):
        return engine
    return name or engine


# What a Codex dream says when there's no model to run it as (``codex_mind``).
CODEX_NO_MODEL = (
    "Choose a Codex model with --model, MNEMOS_HOUR_MODEL, or "
    "mnemos hours runner codex --model <model-id> --write."
)


def codex_mind(path, scope, *, model=None, environ=None, kept=None) -> tuple[str, str, str]:
    """Who a Codex dream is and what runs it: ``(engine, identity, "")``, or
    ``("", "", why)`` when there's no model to run it as.

    The engine, the model given to ``codex exec --model``, is the first of:
    ``model`` (``mnemos life --model``, which the dream's scheduled job
    carries); MNEMOS_HOUR_MODEL; the Codex model the person chose for this
    agent (``state.hour_runner``); the memory's own model when it isn't
    Claude (its resident; for a mind that signs with its name, the model its
    newest introduction under that name gave). Codex runs no Claude model,
    so a memory that is mostly Claude's, or one with nothing signed, needs
    one chosen. ``life.model`` (``mnemos hours model``) is Claude Code's and
    is never read here. The identity is who the dream is, as in
    ``hour_mind``: the declared name for a mind that signs with it.

    ``kept`` stands in for the Codex model kept for the agent, for a check
    made before a new choice is written (``""``: none will be kept)."""
    environ = os.environ if environ is None else environ
    from .interface.context_packet import resident_model

    store = ReadOnlyEngramStore(path)
    try:
        resident = resident_model(store, scope)
        name, introduced, names = _named_resident(store, scope, resident)
    finally:
        store.close()
    chosen = ((model or "").strip() or (environ.get("MNEMOS_HOUR_MODEL") or "").strip()
              or (state.hour_runner(scope["agent_id"])["model"] if kept is None else kept))
    if chosen:
        return chosen, _identity(name, chosen, names), ""
    own = introduced if name else resident
    if not own:
        return "", "", CODEX_NO_MODEL
    if is_claude(own):
        return "", "", (f"This memory is mostly {own}'s; choose a Codex --model explicitly "
                        "(mnemos hours runner codex --model <model-id> --write).")
    return own, _identity(name, own, names), ""


def _unreached(engine, env) -> str:
    """The line a failed hour adds when its model isn't Claude and no endpoint
    reached it (``UNREACHED``), else ``""``."""
    if is_claude(engine) or custom_endpoint(env.get("ANTHROPIC_BASE_URL", "")):
        return ""
    return UNREACHED


def _unfenced(kind, stderr) -> str:
    """The line a failed hour adds when Claude Code refused to start because
    its sandbox couldn't (``UNFENCED``), else ``""``. Claude Code says it on
    ``stderr`` before the first turn, and exits."""
    return UNFENCED if kind == "mine" and "sandbox required but unavailable" in stderr else ""


def _names(store, scope) -> dict[str, str]:
    """What the memory says about who is who (``authorship.memory_names``): an
    hour of a named mind reads as its name, and a question kept for the line it
    runs on is its to answer in its hours as in its sessions. Never fails."""
    return memory_names(store.get_meta, scope)


def _signed(rows, model, names, *, standing=frozenset()) -> list[dict]:
    """What an hour reads of the memory, each row another wrote with who did
    (``by``), where each version of a model holds its own beliefs: the day is
    every version's, and only some of it is this one's. What the person asked
    for (the ids in ``standing``) carries no one's name. As it was, elsewhere."""
    if not each_version(names):
        return rows
    signed = []
    for row in rows:
        author = row.get("author_model") or row.get("model_id") or ""
        theirs = author and row["id"] not in standing and not same_self(author, model, names)
        signed.append({**row, "by": called(author, names)} if theirs else row)
    return signed


def _gather(kind, path, since, scope, model=HOUR_MODEL):
    store = ReadOnlyEngramStore(path)
    try:
        names = _names(store, scope)
        handoffs = _signed(store.handoffs_since(since, **scope), model, names)
        # A note left before the last hour may still be waiting for the person:
        # either hour may leave one, and our hour is for leaving one.
        notes = _signed(store.list_notes(**scope, unread=True, limit=NOTE_LINES), model, names)
        if kind == "ours":
            standing = {row["id"] for row in store.standing_engrams(**scope)} if each_version(names) else ()
            captures = _signed(store.agent_captures_since(since, **scope), model, names, standing=standing)
            return handoffs, captures, [], [], notes
        questions = store.pending_reflections(**scope, limit=10_000, reader_model=model, names=names)
        return handoffs, [], questions, _signed(store.journal_entries(**scope, limit=1), model, names), notes
    finally:
        store.close()


def _prompt(kind, agent_id, since, handoffs, captures, questions, latest, notes, online=None, version=""):
    """The prompt of an own hour or our hour: the agent's words for it, a line
    saying whether it can go online (``online``; None says nothing, as a
    hand-off doesn't, its tools being the agent's own), and what's waiting."""
    words = _words(kind, agent_id, version)
    if online is not None:
        words += "\n\n" + (ONLINE_LINE if online else OFFLINE_LINE)
    def by(item) -> str:
        return f"{item['by']} · " if item.get("by") else ""

    sections = ["What's waiting"]
    for title, items, limit in (("Handoffs", handoffs, HANDOFF_LINES),
                                ("Captures", captures, CAPTURE_LINES)):
        if items:
            lines = [f"{title} since {_minute(since)}"]
            lines.extend(f"- {_minute(item['created_at'])} · {by(item)}{_line(item['content'])} [{item['id']}]"
                         for item in items[:limit])
            if len(items) > limit:
                lines.append(f"- and {len(items) - limit} more")
            sections.append("\n".join(lines))
    if questions:
        lines = ["Open questions"]
        for question in questions[:QUESTION_LINES]:
            excerpt = _line(question["excerpt"])
            lines.append(f"- {_line(question['prompt'])}" + (f" · {excerpt}" if excerpt else "")
                         + f" [{question['target_id']}]")
        if len(questions) > QUESTION_LINES:
            lines.append(f"- and {len(questions) - QUESTION_LINES} more")
        sections.append("\n".join(lines))
    if notes:
        whose = "Notes already left" if any(note.get("by") for note in notes) else "Notes you already left"
        lines = [f"{whose}, not yet read (for context only)"]
        lines.extend(f"- {_minute(note['created_at'])} · {by(note)}{_line(note['text'])}" for note in notes)
        sections.append("\n".join(lines))
    if latest:
        wrote = f", {latest[0]['by']}'s" if latest[0].get("by") else ""
        sections.append(f"Latest journal entry{wrote}, {_minute(latest[0]['created_at'])}\n"
                        f"- {_line(latest[0]['text'])} [{latest[0]['id']}]")
    if len(sections) == 1:
        sections.append("Nothing.")
    return words + "\n\n---\n\n" + "\n\n".join(sections)


def _said_in_dreams(records) -> set[str]:
    """The questions earlier dreams on the live store were given: each is asked
    in one dream, and then let go (``_dream_material``). A dream that failed or
    was stopped may not have come to them, so what it left unanswered is asked
    in the next."""
    said: set[str] = set()
    for record in records:
        if (record.get("kind") == "dream" and record.get("store") == "live"
                and record.get("status") == "done" and not _was_stopped(record)):
            said.update(i for i in record.get("said") or [] if isinstance(i, str))
    return said


def _words_of(store, engram_id) -> tuple[str, str]:
    """A memory's words, on one line and cut to DREAM_TEXT_CHARS, and the day
    it was kept; ``("", "")`` when it can't be read."""
    try:
        engram = store.get_engram(engram_id)
    except Exception:
        return "", ""
    if engram is None:
        return "", ""
    text = " ".join((engram.content or "").split())
    if len(text) > DREAM_TEXT_CHARS:
        text = text[:DREAM_TEXT_CHARS - 1] + "…"
    return text, local_day(engram.created_at)


def _dream_material(path, since, scope, model, said) -> dict:
    """What a dream is given, read only. What's fading, oldest asked first; what
    keeps coming back; every belief (its own version's, where each holds its
    own), and those asked whether they still hold;
    what came in since the last dream, newest first; and new memories beside
    older ones that rhyme (``_rhymes``). Questions a session stopped asking,
    after three showings unanswered, come too: the dream is the time set aside
    for them. One an earlier dream was given (``said``) is not given again:
    asked once more, in its own time, and then let go."""
    store = ReadOnlyEngramStore(path)
    try:
        names = _names(store, scope)
        asked = [q for q in store.pending_reflections(**scope, limit=10_000, reader_model=model,
                                                       max_surfacings=sys.maxsize, names=names)
                 if q["id"] not in said]

        def given(kind, limit, newest=False):
            items = [q for q in asked if q["kind"] == kind]
            if newest:
                items = [q for q in reversed(items) if (q.get("created_at") or "") > since]
            out = []
            for question in items[:limit]:
                text, kept = _words_of(store, question["target_id"])
                out.append({**question, "text": text or _line(question.get("excerpt") or ""), "kept": kept})
            return out

        try:
            beliefs = [{"id": b.id, "content": " ".join((b.content or "").split()),
                        "confidence": b.confidence}
                       for b in store.get_beliefs(scope["agent_id"], active_only=True)
                       if not each_version(names) or same_self(b.author_model, model, names)]
        except Exception:
            beliefs = []
        material = {
            "fading": given("lesson", DREAM_FADING),
            "facts": given("fact", DREAM_FADING),
            "returning": given("belief", DREAM_RETURNING),
            "reaffirm": given("reaffirm", 10_000),
            "new": given("impact", DREAM_NEW, newest=True),
            "beliefs": beliefs,
        }
        material["rhymes"], material["rhymes_unseen"] = _rhymes(store, path, scope, since)
        return material
    finally:
        store.close()


def _rhymes(store, path, scope, since) -> tuple[list[dict], str]:
    """New memories beside older ones near them in meaning, and why they
    couldn't be looked for (``""`` when they were): for each memory the agent
    kept since the last dream, the newest first, the nearest it kept at least
    RHYME_OLDER before, that no link joins to it already, near enough to rhyme
    and not so near it says the same again (RHYME_SIMILARITY). At most
    DREAM_RHYMES, each older memory in one. None where meaning can't be
    searched on this machine, or the search fails: the dream is given the
    rest, and the hour's record says why (``rhymes_unseen``), where until
    now the rhymes were gone without a word."""
    try:
        from .store.embedding_index import EmbeddingIndex

        index = EmbeddingIndex(db_path=str(path), read_only=True)
        if not index.available:
            return [], _unsearchable(index)
        conn = store._get_conn()
        fresh = [dict(row) for row in conn.execute(
            "SELECT id, content, created_at FROM engrams "
            "WHERE owner_agent_id=? AND person_id=? AND project_scope=? AND author_kind='agent' "
            "AND state='active' AND standing=0 AND created_at > ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (scope["agent_id"], scope["person_id"], scope["project_scope"], since, RHYME_NEW_LOOKED_AT),
        ).fetchall()]
        if not fresh:
            return [], ""
        cutoff = (datetime.now(timezone.utc) - RHYME_OLDER).isoformat()
        older = {row["id"]: dict(row) for row in conn.execute(
            "SELECT id, content, created_at FROM engrams "
            "WHERE owner_agent_id=? AND person_id=? AND project_scope=? AND author_kind='agent' "
            "AND state IN ('active', 'dormant') AND created_at < ?",
            (scope["agent_id"], scope["person_id"], scope["project_scope"], cutoff),
        ).fetchall()}
        if not older:
            return [], ""
        low, high = RHYME_SIMILARITY
        pairs: list[dict] = []
        used: set[str] = set()
        for new in fresh:
            linked = {row[0] for row in conn.execute(
                "SELECT target_id FROM connections WHERE source_id=? "
                "UNION SELECT source_id FROM connections WHERE target_id=?",
                (new["id"], new["id"]),
            ).fetchall()}
            for older_id, similarity in index.search_candidates(
                    new["content"], [i for i in older if i not in used and i not in linked],
                    k=5, floor=low, timeout=30):
                if similarity >= high:
                    continue
                then = older[older_id]
                pairs.append({
                    "now": {"id": new["id"], "text": _words_of(store, new["id"])[0]},
                    "then": {"id": older_id, "text": _words_of(store, older_id)[0],
                             "kept": local_day(then["created_at"])},
                    "similarity": round(similarity, 3),
                })
                used.add(older_id)
                break
            if len(pairs) >= DREAM_RHYMES:
                break
        # A search that couldn't embed turns meaning off for the process, and
        # finds nothing from then on.
        return pairs, "" if index.available else _unsearchable(index)
    except Exception as exc:
        return [], f"{type(exc).__name__}: {_line(str(exc))}" if str(exc) else type(exc).__name__


def _unsearchable(index) -> str:
    """Why meaning can't be searched with this index."""
    return _line(str(getattr(index, "unavailable_reason", None) or "meaning search is off on this machine"))


# A question's machinery, which a dream needn't read: the memories it was
# counted from, and how to answer, which mnemos_reflect's description says.
_EVIDENCE = re.compile(r"\s*\[(?:evidence|belief):[^\]]*\]")
_HOW_TO_ANSWER = ("Is there something you believe here?", "Still true? Verdict")


def _asked(prompt) -> list[str]:
    """A question's own lines, without its machinery (``_EVIDENCE``,
    ``_HOW_TO_ANSWER``), each on one line."""
    lines = []
    for line in _EVIDENCE.sub("", prompt or "").splitlines():
        line = " ".join(line.split())
        for how in _HOW_TO_ANSWER:
            if how in line:
                line = line[:line.index(how)].rstrip()
        if line:
            lines.append(line)
    return lines


def _belief_words(prompt) -> str:
    """The belief a "still true?" question names, between its quotes, without
    the "…" that marks where the question cut it short; or ``""``."""
    match = re.search(r'You hold this belief: "(.*)"', " ".join((prompt or "").split()))
    return match.group(1).rstrip("…").rstrip() if match else ""


def _asks_of(belief, words) -> bool:
    """Whether a "still true?" question's words (``_belief_words``) are this
    belief's: its words, or the start of them where the question cut them."""
    return bool(words) and belief.startswith(words[:120])


def _dream_prompt(agent_id, material, version="") -> str:
    words = _words("dream", agent_id, version)
    sections = []
    if material["fading"]:
        sections.append("What's fading\n" + "\n".join(
            f"- {q['text']}" + (f" (kept {q['kept']})" if q["kept"] else "") + f" [{q['target_id']}]"
            for q in material["fading"]))
    if material.get("facts"):
        sections.append(
            "Facts fading: still true?\n"
            "(Answer with a verdict: still_true, changed, no_longer_true or unsure. If you "
            "can't tell, say unsure, and it's left as it is. If it changed, correct it with "
            "mnemos_correct too.)\n"
            + "\n".join(
                f"- {q['text']}" + (f" (kept {q['kept']})" if q["kept"] else "") + f" [{q['target_id']}]"
                for q in material["facts"]))
    if material["returning"]:
        lines = ["What keeps coming back"]
        for q in material["returning"]:
            asked = _asked(q["prompt"]) or [_line(q["prompt"])]
            lines.append(f"- {asked[0]}")
            lines.extend(f"  {line}" for line in asked[1:])
            lines.append(f"  [{q['target_id']}]")
        sections.append("\n".join(lines))
    if material["beliefs"] or material["reaffirm"]:
        # A belief asked whether it still holds carries the question's id on its
        # own line; one whose belief isn't listed is asked on a line of its own.
        asking = [(_belief_words(q["prompt"]), q) for q in material["reaffirm"]]
        lines = ["What you believe"]
        for b in material["beliefs"]:
            q = next((q for words, q in asking if _asks_of(b["content"], words)), None)
            if q is not None:
                asking = [(words, other) for words, other in asking if other is not q]
            lines.append(f"- {b['content']} (held at {round(b['confidence'] * 100)}%)"
                         + (f" Still true? [{q['target_id']}]" if q else ""))
        lines.extend(f"- Still true? {words or _line(q['prompt'])} [{q['target_id']}]"
                     for words, q in asking)
        sections.append("\n".join(lines))
    if material["new"]:
        sections.append("New since the last dream\n" + "\n".join(
            f"- {q['text']} [{q['target_id']}]" for q in material["new"]))
    if material["rhymes"]:
        sections.append("Side by side\n" + "\n".join(
            f"- now: {pair['now']['text']} [{pair['now']['id']}]\n"
            f"  then, {pair['then']['kept']}: {pair['then']['text']} [{pair['then']['id']}]"
            for pair in material["rhymes"]))
    if not sections:
        sections.append("Nothing.")
    return words + "\n\n---\n\n" + "\n\n".join(sections)


def _prepare(kind, store, since, scope, model, agent_id, records, online=None, version=""):
    """An hour's prompt, what was waiting for it, why it would skip (``""`` when
    it wouldn't), the questions a dream is given (``[]`` for the others), and
    what the hour's record notes besides: a dream's ``rhymes_unseen``, why its
    rhymes couldn't be looked for, when they couldn't (``{}`` otherwise).
    ``online`` is whether an own hour or our hour has the web (``_prompt``)."""
    if kind == "dream":
        material = _dream_material(store, since, scope, model, _said_in_dreams(records))
        waiting = {key: len(material[key]) for key in ("fading", "facts", "returning", "reaffirm", "new", "rhymes")}
        waiting["questions"] = (waiting["fading"] + waiting["facts"] + waiting["returning"]
                                + waiting["reaffirm"] + waiting["new"])
        # A dream runs on its questions and its rhymes: a new memory with no
        # question and no rhyme gives it nothing, so the skip says what was
        # looked for, and why the rhymes couldn't be, when they couldn't.
        unseen = material["rhymes_unseen"]
        skip = "" if waiting["questions"] or waiting["rhymes"] else (
            "Nothing to dream over: no memory's question waits, and "
            + (f"whether anything kept since {_minute(since)} echoes an older memory couldn't be "
               f"looked for ({unseen})." if unseen else
               f"nothing kept since {_minute(since)} echoes an older memory.")
        )
        said = [q["id"] for key in ("fading", "facts", "returning", "reaffirm", "new") for q in material[key]]
        return _dream_prompt(agent_id, material, version), waiting, skip, said, (
            {"rhymes_unseen": unseen} if unseen else {})
    handoffs, captures, questions, latest, notes = _gather(kind, store, since, scope, model)
    waiting = {"handoffs": len(handoffs), "captures": len(captures), "questions": len(questions)}
    skip = (f"No handoffs or captures since {_minute(since)}."
            if kind == "ours" and not handoffs and not captures else "")
    prompt = _prompt(kind, agent_id, since, handoffs, captures, questions, latest, notes, online, version)
    return prompt, waiting, skip, [], {}


def _there(path) -> bool:
    """Whether ``path`` exists for this process. A scheduled hour on macOS may
    not look inside ~/Documents (launchd jobs get no access to it), and
    there a folder it can't see isn't there, rather than an error that ends
    the hour."""
    try:
        return path.exists()
    except OSError:
        return False


def _life_config() -> dict:
    """The ``life`` section of Mnemos's config, read as ``embeddings.provider``
    is (``~/.mnemos/config.json`` under the HOME the hour runs with), or an
    empty one when there is none or it can't be read."""
    try:
        from .config.loader import load_config

        section = load_config().get("life")
    except Exception:
        return {}
    return section if isinstance(section, dict) else {}


def read_dirs() -> list[Path]:
    """The folders an hour may read besides its studio: ``life.read_dirs`` in
    Mnemos's config, a list of folders, each relative to HOME or absolute.
    None unless the config names them. Until 2026-10-20 the two folders
    Riley's hours read were named in this file, so an hour on anyone's machine
    could read that person's folders of the same names. A folder that isn't
    there for this process is left out (``_there``), and an entry that isn't a
    folder's name names none."""
    named = _life_config().get("read_dirs")
    if not isinstance(named, list):
        return []
    folders: list[Path] = []
    for name in named:
        if not isinstance(name, str) or not name:
            continue
        try:
            path = Path(os.path.normpath(Path.home() / Path(name).expanduser()))
        except RuntimeError:  # ~someone, whose home can't be found
            continue
        if path not in folders and _there(path):
            folders.append(path)
    return folders


def budget(kind, *, max_minutes=None, max_tokens=None, max_seconds=None,
           agent_id=None, version="") -> tuple[float, int, str]:
    """What one hour may spend: ``(seconds, tokens, "")``, or with the third
    saying why no hour can run.

    Each comes from the first of these that sets it: what the caller passes
    (``mnemos life --max-minutes``, ``--max-tokens``); a host app's budget for
    the one hour it runs, MNEMOS_HOUR_MINUTES and MNEMOS_HOUR_TOKEN_CEILING;
    for minutes, what the person chose for this agent's hour (``agent_id``;
    ``state.chosen_minutes``); Mnemos's config, ``life.minutes.<kind>``
    (``state.configured_minutes``, which ``mnemos hours`` and the page show
    too) and ``life.token_ceiling.<kind>``; DEFAULT_MINUTES and
    DEFAULT_TOKEN_CEILING.
    A host app gives a new mind a gentler cap this way, and the defaults stay
    as they were. A setting that isn't a number above zero (a whole one, for
    tokens) runs no hour, rather than one on a budget nobody chose."""
    config = _life_config()
    wrong: list[str] = []

    def first(passed, setting, key, default, unit, whole, chosen=None, configured=None):
        if passed is not None:
            return passed
        value, where = os.environ.get(setting, "").strip(), setting
        if not value and chosen is not None:
            return chosen
        if not value and configured is not None:
            return configured()
        if not value:
            section = config.get(key)
            value = section.get(kind) if isinstance(section, dict) else None
            where = f"life.{key}.{kind} in Mnemos's config"
            if value is None:
                return default
        number = state.above_zero(value, whole=whole)
        if number is None:
            wrong.append(f"{where} needs {unit} above zero, not {value!r}.")
            return default
        return number

    def configured_minutes():
        try:
            minutes = state.configured_minutes(kind)
        except ValueError as exc:
            wrong.append(str(exc))
            return DEFAULT_MINUTES[kind]
        return DEFAULT_MINUTES[kind] if minutes is None else minutes

    if max_seconds is None:
        max_seconds = first(max_minutes, MINUTES_SETTING, "minutes", DEFAULT_MINUTES[kind],
                            "a number of minutes", False,
                            state.chosen_minutes(agent_id, kind, version) if agent_id else None,
                            configured_minutes) * 60
    max_tokens = first(max_tokens, TOKEN_CEILING_SETTING, "token_ceiling",
                       DEFAULT_TOKEN_CEILING[kind], "a whole number of tokens", True)
    return max_seconds, max_tokens, " ".join(wrong)


def hour_online(agent_id, kind, version="") -> bool:
    """Whether this hour has the web: the person turned it on for it
    (``state.hour_online``, which keeps an own hour set up before the setting
    existed as it was). Read when the hour starts, so a change applies at the
    next one. A dream never; and when it can't be told, not."""
    if kind not in ONLINE_KINDS:
        return False
    try:
        return bool(state.hour_online(agent_id, kind, version))
    except Exception:
        return False


def hour_tools(kind, online) -> tuple[str, tuple[str, ...]]:
    """The tools an hour has (``--tools``) and the ones allowed without asking
    (every one but those Claude Code allows anyway, or ``--permission-prompts
    none`` would deny it): ``TOOLS`` and ``ALLOW``, with the web when it is
    online."""
    named, allowed = TOOLS[kind], ALLOW[kind]
    if online and kind in ONLINE_KINDS:
        named = ",".join([*named.split(","), *WEB_TOOLS]) if named else ",".join(WEB_TOOLS)
        allowed = (*allowed, *WEB_TOOLS)
    return named, allowed


def _studio_settings(studio: Path) -> list[Path]:
    """The Claude Code settings files in the studio (``STUDIO_SETTINGS``), or
    its ``.claude`` itself when that is a link: what it points at (the
    person's own ``~/.claude``, say) is never touched, only the link."""
    claude = studio / ".claude"
    if claude.is_symlink():
        return [claude]
    return [studio / name for name in STUDIO_SETTINGS if os.path.lexists(studio / name)]


def _set_aside(studio: Path, folder: Path):
    """Move the studio's Claude Code settings, if any, into the hour's own
    folder (``folder/set-aside``) before the hour starts, yielding where each
    was once it has moved. A file the agent wrote there in an hour, or that
    came by any other way, would otherwise configure the next one: its hooks
    run outside the sandbox. A link moves as the link."""
    for path in _studio_settings(studio):
        target = folder / "set-aside" / path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(target))
        yield str(path)


# Mnemos's own settings the hour's memory server reads, passed to it by name
# when the hour has them (``_server_env``): who signs a write the agent didn't
# sign (MNEMOS_AGENT_MODEL), what the person is called, whether the machine's
# shared memory is on and where, and which meaning search is used. Never a
# key or a key's file, nor a setting the server's arguments already decide
# (its store, agent, person and scope), nor the hour's own budget and model.
HOUR_SERVER_ENV = (
    "MNEMOS_AGENT_MODEL", "MNEMOS_PERSON_NAME", "MNEMOS_SHARED_MEMORY", "MNEMOS_SHARED_MEMORY_DB",
    "MNEMOS_EMBEDDING_PROVIDER", "MNEMOS_EMBEDDING_MODEL", "MNEMOS_SHARED_MODEL",
)


# What the hour's claude process is never given: the way to the person's own
# keys (their ssh and gpg agents, their desktop's keyring) ...
AGENT_SOCKETS = ("SSH_AUTH_SOCK", "SSH_AGENT_PID", "GPG_AGENT_INFO", "DBUS_SESSION_BUS_ADDRESS")
# ... and any other variable that names a secret, unless Claude Code or Mnemos
# goes by it (``_hour_keeps``). An hour that can read the web can also send
# what it reads, and no one is watching it.
_NAMES_A_SECRET = re.compile(
    r"TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|CREDENTIAL|API_?KEY|ACCESS_KEY|PRIVATE_KEY|(?:^|_)(?:KEY|PAT|AUTH)$",
    re.IGNORECASE,
)
_OWN_ENV = ("ANTHROPIC_", "CLAUDE_", "MNEMOS_", "MAX_")
# A Claude Code that reaches its model through a cloud (``CLAUDE_CODE_USE_BEDROCK``
# and the like) signs in with that cloud's own credentials.
_CLOUD_ENV = ("AWS_", "GOOGLE_", "GCLOUD_", "CLOUDSDK_", "AZURE_")
# What the hour's shell is given of that process's environment. Every other
# variable is unset before each command it runs: a secret can have any name, so
# the shell gets what is known to be none rather than all but what looks like one.
SHELL_ENV = (
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "PWD", "LANG", "LANGUAGE", "TERM", "COLORTERM", "TZ",
    "TMPDIR", "TMP", "TEMP",
    # How Mnemos's own commands know the agent is typing, not the person.
    "AI_AGENT",
    # The sandbox sets these itself, to its own proxy.
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy",
)
_SHELL_ENV_PREFIXES = ("LC_", "XDG_", "MNEMOS_", "CLAUDE")
# The only names a settings file can unset.
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _hour_keeps(name: str, environ) -> bool:
    """Whether the hour's claude process is given ``name`` from the
    environment it was started in."""
    if name in AGENT_SOCKETS or not _ENV_NAME.fullmatch(name):
        return False
    if name.startswith(_OWN_ENV) or not _NAMES_A_SECRET.search(name):
        return True
    through_a_cloud = any(key.startswith("CLAUDE_CODE_USE_") and str(value).strip().lower() not in ("", "0", "false")
                          for key, value in environ.items())
    return through_a_cloud and name.startswith(_CLOUD_ENV)


def _kept_from_the_shell(environ=None) -> list[str]:
    """The variables unset before every command the hour's shell runs: the
    endpoint's keys, always, and everything in the hour's environment but
    what the shell needs (``SHELL_ENV``)."""
    environ = os.environ if environ is None else environ
    return [*ENDPOINT_KEYS, *sorted(
        name for name in environ
        if name not in ENDPOINT_KEYS and _ENV_NAME.fullmatch(name) and not (
            name in SHELL_ENV
            or (name.startswith(_SHELL_ENV_PREFIXES) and not _NAMES_A_SECRET.search(name))
        )
    )]


def _server_env(hour_id, environ=None) -> dict[str, str]:
    """The "env" of the hour's memory server in its mcp.json: the hour's id,
    and each of HOUR_SERVER_ENV the hour's environment sets. An MCP client
    starts a server with a small environment of its own and this block, so
    until now MNEMOS_AGENT_MODEL set for `mnemos life` never reached the
    server, and the hour's writes were signed by whatever else resolved."""
    environ = os.environ if environ is None else environ
    env = {"MNEMOS_HOUR_ID": hour_id}
    env.update((name, environ[name]) for name in HOUR_SERVER_ENV if (environ.get(name) or "").strip())
    return env


def _files_and_command(kind, hour_id, folder, store, scope, claude_bin, mnemos_bin, model=HOUR_MODEL,
                       online=False, environ=None, runner="claude-code", config_dir=None):
    """The hour's mcp.json, its settings.json and its command. ``environ`` is
    the environment its claude process runs with (``os.environ`` when not
    given): what of Mnemos's own settings its memory server is given comes
    from it (``_server_env``).

    With the Codex runner (a dream; ``claude_bin`` is then the codex
    command), the second is the model catalog Codex runs it with instead of
    settings.json (``codex_dream.model_catalog``), read from Codex's login
    (``config_dir``), and the command asks Codex first whether it can run
    one walled in (``codex_dream.command``). Its memory server keeps to this
    store: shared memory off, and a light wake, which spends nothing a
    session would."""
    folders = read_dirs()
    named, allowed = hour_tools(kind, online)
    mcp = {"mcpServers": {"mnemos": {
        "type": "stdio", "command": mnemos_bin,
        "args": ["--db-path", str(store), "--agent-id", scope["agent_id"],
                 "--person-id", scope["person_id"], "--project-scope", scope["project_scope"], "serve"],
        "env": _server_env(hour_id, environ),
    }}}
    if runner == "codex":
        from . import codex_dream

        mcp["mcpServers"]["mnemos"]["env"].update(MNEMOS_SHARED_MEMORY="off", MNEMOS_WAKE="light")
        mcp["mcpServers"]["mnemos"]["env"].pop("MNEMOS_SHARED_MEMORY_DB", None)
        return (mcp, codex_dream.model_catalog(model, config_dir),
                codex_dream.command(claude_bin, model, folder, mcp, config_dir))
    from .setup import scheduler

    deny = []
    for directory in folders:
        deny.append(f"Edit(/{directory}/**)")
    # Nor may the agent write Claude Code's settings where an hour could find
    # them: in its studio, or a folder it reads. Claude Code holds every tool
    # that writes a file to the Edit rules.
    for directory in (studio_dir(scope["agent_id"]), *folders):
        deny.append(f"Edit(/{directory}/.claude/**)")
    # The secrets in the home the hour runs with, and in the account's own
    # when that is another: a host app runs an hour with a HOME of its own.
    homes = [Path.home()]
    account = scheduler.account_home()
    if os.path.normpath(account) != os.path.normpath(homes[0]):
        homes.append(account)
    secrets = [home / name for name in SECRET_PATHS for home in homes]
    # And the settings of the Claude login the hours use, when it isn't
    # ~/.claude: the endpoint's key may be kept there too.
    login = state.claude_code_user_settings(config_dir, environ)
    secrets.extend(path for path in (login, login.with_name("settings.local.json")) if path not in secrets)
    for path in secrets:
        deny.extend([f"Read(/{path})", f"Read(/{path}/**)"])
    # On Linux /proc/<pid>/environ holds a process's whole environment, this
    # one's too. It's named wherever it is, not under /proc: Claude Code walls
    # the shell off from each file such a path matches, one by one, and a process
    # that ended in between made the command fail (one or two in ten, on a busy
    # machine). The shell sees no processes but its own.
    deny.extend(["Read(//**/.env)", "Read(//**/.env.*)", "Read(//**/environ)"])
    if kind == "mine":
        deny.extend(BASH_DENY)
    if kind == "dream":
        deny.extend(DREAM_DENY)
    # A dream wakes light (who it's with, how they work, where it was), and so
    # spends nothing a session would: a reply of the person's, a note waiting
    # for them, a question's turn.
    hook = shlex.join([
        mnemos_bin, "hook", "session-start", "--agent-id", scope["agent_id"],
        "--person-id", scope["person_id"], "--project-scope", scope["project_scope"],
        "--db-path", str(store), *(["--wake", "light"] if kind == "dream" else []),
    ])
    settings = {
        "hooks": {"SessionStart": [{"matcher": "*", "hooks": [{
            "type": "command", "command": hook, "timeout": 15,
        }]}]},
        "permissions": {"defaultMode": "acceptEdits", "allow": list(allowed), "deny": deny},
        # The endpoint's key reaches the claude process (``endpoint_env``),
        # never a command the agent's shell runs: Claude Code unsets these
        # before each sandboxed command, and every command here is sandboxed.
        # Where the sandbox can't start (Linux without bubblewrap or socat),
        # Claude Code would warn on stderr and run them all without it: an hour
        # that has a shell doesn't start then. One without a shell runs.
        "sandbox": {"enabled": True, "autoAllowBashIfSandboxed": True,
                    "allowUnsandboxedCommands": False,
                    "failIfUnavailable": "Bash" in named.split(","),
                    "credentials": {"envVars": [
                        {"name": name, "mode": "deny"} for name in _kept_from_the_shell(environ)]}},
    }
    # The hour loads none of the person's own Claude Code settings (their user
    # and local settings, whose hooks, another Mnemos's among them, would run
    # in the agent's hour): only its studio's, this file and its own MCP
    # config, as Mnemos's model does (mnemos/llm.py). The wake still comes
    # from Mnemos's own hook, in this file.
    cmd = [claude_bin, "--model", model, "--restricted",
           "--tools", named,
           "--setting-sources", "project",
           "--strict-mcp-config", "--mcp-config", str(folder / "mcp.json"),
           "--settings", str(folder / "settings.json"),
           "--permission-mode", "acceptEdits", "--permission-prompts", "none",
           "--output-format", "stream-json", "--verbose",
           "--no-session-persistence", "-p"]
    for directory in folders if kind != "dream" else []:
        cmd += ["--add-dir", str(directory)]
    return mcp, settings, cmd


def _tokens(usages):
    return {name: sum(usage.get(field, 0) for usage in usages) for name, field in (
        ("input", "input_tokens"), ("output", "output_tokens"),
        ("cache_creation", "cache_creation_input_tokens"), ("cache_read", "cache_read_input_tokens"),
    )}


def _web_used(blocks, web, seen) -> None:
    """Add to ``web`` the searches and pages among these content blocks: each
    WebSearch's query and WebFetch's address, once per call (``seen``, the
    calls' ids: a message can come again in the stream), in order, at most
    WEB_ITEMS of each, each at most WEB_ITEM_CHARS."""
    for block in blocks if isinstance(blocks, list) else []:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        into, field = {"WebSearch": ("searched", "query"), "WebFetch": ("read", "url")}.get(
            block.get("name"), (None, None))
        if into is None:
            continue
        call = block.get("id")
        if call is not None:
            if call in seen:
                continue
            seen.add(call)
        given = block.get("input")
        value = given.get(field) if isinstance(given, dict) else None
        if isinstance(value, str) and value.strip() and len(web[into]) < WEB_ITEMS:
            web[into].append(value.strip()[:WEB_ITEM_CHARS])


# The plan a gateway serves a model on, which it may leave off the name it
# reports the model by (``_same_model``).
_GATEWAY_PLANS = ("-subscription",)
# Claude Code's short names for one family of Claude's models, and for none
# in particular (``_same_model``; ``state.is_claude`` knows them all).
_CLAUDE_FAMILIES = ("opus", "sonnet", "haiku", "fable")
_CLAUDE_ANY = ("opusplan", "best", "default")
_CONTEXT_ASKED = re.compile(r"\[[^\[\]]*\]$")


def _provider_and_name(model: str) -> tuple[str, str]:
    """A model id, lowercased, split at its last "/" into the provider's path
    and the model's own name, without a gateway plan (``_GATEWAY_PLANS``):
    ``ollama-cloud/deepseek-v4.1-flash-subscription`` is
    ``("ollama-cloud", "deepseek-v4.1-flash")``."""
    provider, _, name = model.strip().lower().rpartition("/")
    for plan in _GATEWAY_PLANS:
        if name.endswith(plan) and len(name) > len(plan):
            name = name[:-len(plan)]
    return provider, name


def _same_model(configured: str, seen: str) -> bool:
    """Whether the model an hour reports is the one it was started as. Through
    a gateway the harness can report the provider's short name for exactly the
    model asked for: ``ollama-cloud/deepseek-v4.1-flash-subscription`` runs as
    ``deepseek-v4.1-flash``. So the provider's path and the plan are set
    aside, and nothing else: no version, date or family is, since the guard is
    there to stop a different model writing as this mind. Where both name a
    provider, it is the same one. Not ``authorship.same_mind``, which takes
    every version of a line as one mind, nor its base id, which reads
    ``deepseek-v4`` and ``deepseek-v3`` alike."""
    if configured == seen:
        return True
    # ``claude-opus-5-5[1m]`` asks for a longer context, and reports itself
    # without it: the same model.
    configured, seen = _CONTEXT_ASKED.sub("", configured.strip()), _CONTEXT_ASKED.sub("", seen.strip())
    if configured == seen:
        return True
    # Claude Code's own names for its models, which it reports by their ids:
    # ``opus`` runs as ``claude-opus-5-5``. A name for no one model (``best``,
    # ``default``, ``opusplan``) takes any of Claude's.
    alias = configured.lower()
    if alias in _CLAUDE_FAMILIES:
        return _provider_and_name(seen)[1].startswith(f"claude-{alias}-")
    if alias in _CLAUDE_ANY:
        return state.is_claude(seen)
    (ours, name), (theirs, reported) = _provider_and_name(configured), _provider_and_name(seen)
    return bool(name) and name == reported and (not ours or not theirs or ours == theirs)


def _watch(cmd, studio, env, folder, prompt, max_seconds, max_tokens, hour=HOUR_MODEL,
           runner="claude-code"):
    """Run the hour's command and read what it streams: its usage, the web
    it used, and whether it ran as the model it was started as. It is
    stopped at the time limit or the token ceiling. Codex says what its
    turn used only when the turn ends, so for a Codex dream the time limit
    is the only bound: one that went past the ceiling is recorded so.

    A Codex dream's events are read through ``codex_dream.Events``, which
    stops the run at the first thing it does that isn't its memory's
    (``guard``). Codex runs in a process group of its own, and the whole
    group is stopped, so its memory server goes with it. Its exec events
    don't say which model served it: the hour's model is the one asked for."""
    from .codex_dream import Events

    codex = Events() if runner == "codex" else None
    usage_by_id = {}
    web = {"searched": [], "read": []}
    web_calls: set = set()
    result = None
    model = hour if codex else ""
    seen_model = None
    past_ceiling = False
    last_synthetic = ""
    stopped = []
    stop_lock = threading.Lock()
    with (folder / "stderr.txt").open("w") as stderr, (folder / "stream.jsonl").open("w") as stream:
        proc = subprocess.Popen(cmd, cwd=studio, env=env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=stderr, text=True, bufsize=1,
                                **({"start_new_session": True} if codex else {}))

        def stop(cause):
            with stop_lock:
                if stopped:
                    return
                stopped.append(cause)
            if codex:
                _stop_group(proc)
                return
            proc.terminate()
            try:
                proc.wait(timeout=STOP_GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                proc.kill()

        timer = threading.Timer(max_seconds, lambda: stop("time"))
        timer.start()
        try:
            try:
                proc.stdin.write(prompt)
                proc.stdin.close()
            except BrokenPipeError:
                pass
            for raw in proc.stdout:
                stream.write(raw)
                stream.flush()
                try:
                    event = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if codex:
                    event = codex.accept(event) if isinstance(event, dict) else None
                    if codex.forbidden:
                        stop("guard")
                    if event is None:
                        continue
                if event.get("type") == "system" and event.get("subtype") == "init":
                    model = event.get("model") or ""
                    if (isinstance(model, str) and model and model != "<synthetic>"
                            and not _same_model(hour, model)):
                        seen_model = model
                        stop("guard")
                elif event.get("type") == "assistant":
                    message = event.get("message") or {}
                    message_model = message.get("model")
                    if message_model == "<synthetic>":
                        for block in message.get("content") or []:
                            if block.get("type") == "text":
                                last_synthetic = block.get("text") or ""
                                break
                        continue
                    if (isinstance(message_model, str) and message_model
                            and not _same_model(hour, message_model)):
                        seen_model = message_model
                        stop("guard")
                    _web_used(message.get("content"), web, web_calls)
                    usage_key = message.get("id") or event.get("uuid")
                    if usage_key:
                        usage_by_id[usage_key] = message.get("usage") or {}
                    running = sum(u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                                  + u.get("output_tokens", 0) for u in usage_by_id.values())
                    if running > max_tokens:
                        stop("tokens")
                elif event.get("type") == "result":
                    result = event
                    if codex:
                        # Codex says what a turn used only when it ends, so
                        # the ceiling can't stop it: going past is recorded.
                        used = event.get("usage") or {}
                        past_ceiling = used.get("input_tokens", 0) + used.get("output_tokens", 0) > max_tokens
            rc = proc.wait()
        finally:
            if proc.poll() is None:
                stop("error")
                proc.wait()
            timer.cancel()
            timer.join()
            proc.stdout.close()
    tokens = _tokens([result.get("usage", {})] if result is not None else list(usage_by_id.values()))
    cause = stopped[0] if stopped else ""
    if codex and codex.forbidden:
        status, reason = "failed", f"Codex attempted a non-memory action: {codex.forbidden}."
    elif seen_model is not None:
        status, reason = "skipped", (
            f"The hour ran as {seen_model}, not {hour}, so nothing it wrote was kept."
        )
    elif cause == "tokens":
        status, reason = "done", f"{STOPPED}token ceiling ({max_tokens:,})."
    elif cause == "time":
        status, reason = "done", f"{STOPPED}time limit ({max_seconds / 60:g} minutes)."
    elif codex and rc != 0:
        status, reason = "failed", f"codex exited with code {rc}: " + (folder / "stderr.txt").read_text()[-400:].strip()
        if result is not None and result.get("is_error"):
            reason = "The session ended with an error: " + _line(str(result.get("result", ""))) + "; " + reason
    elif result is not None and result.get("is_error"):
        # One that never started says why on stderr alone: its result is empty.
        said = _line(str(result.get("result") or "")) or (folder / "stderr.txt").read_text()[-400:].strip()
        status, reason = "failed", "The session ended with an error: " + said
    elif result is not None:
        status, reason = "done", ""
    elif rc != 0:
        status, reason = "failed", f"claude exited with code {rc}: " + (folder / "stderr.txt").read_text()[-400:].strip()
    else:
        status, reason = "failed", "codex ended without a result." if codex else "claude ended without a result."
    if status == "done" and not reason and past_ceiling:
        reason = (f"Went past the token ceiling ({max_tokens:,}): Codex reports tokens only "
                  "when its turn ends.")
    if status == "done" and not reason and last_synthetic:
        reason = "Claude Code said: " + _line(last_synthetic)
    outcome = {
        "model": model, "status": status, "reason": reason, "tokens": tokens,
        "session_id": result.get("session_id", "") if result is not None else "",
    }
    if web["searched"] or web["read"]:
        outcome["web"] = web
    return outcome, seen_model is not None or bool(codex and codex.forbidden)


def _stop_group(proc) -> None:
    """Stop a process and everything it started (its process group, which it
    leads: ``start_new_session``), the gentle way first, then for good."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=STOP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _answered(store, ids) -> list[str]:
    """Which of these questions have an answer now."""
    if not ids:
        return []
    marks = ", ".join("?" for _ in ids)
    return [row[0] for row in store._get_conn().execute(
        f"SELECT id FROM reflection_queue WHERE id IN ({marks}) AND answered_at IS NOT NULL", list(ids),
    ).fetchall()]


def _hand_off(kind, *, resolved, scope, live, hours, dry_run, out, model=None) -> dict:
    """An hour handed to the agent: the prompt the hour would get, printed to
    ``out`` for the agent to take in its own session, and recorded like any
    hour (a done hour on the live store) so the next one's material moves on
    and the same material can't be handed twice. Nothing is run, nothing is
    written to memory, and the store is not touched."""
    records_path = hours / "hours.jsonl"
    studio = studio_dir(resolved.agent_id)

    def fenced(prompt):
        fence = HANDOFF_FENCE.format(kept=HANDOFF_KEPT[kind], studio=studio)
        return fence + "\n\n---\n\n" + prompt

    if dry_run:
        if not live.exists():
            return {"status": "failed", "reason": f"There is no memory store at {live}."}
        records = _records(records_path)
        since = since_for(kind, records)
        model = hand_off_model(live, scope, model, kind)
        prompt, waiting, skip, said, noted = _prepare(kind, live, since, scope, model, resolved.agent_id, records)
        print(f"Dry run · {kind} hour · hand-off · nothing recorded", file=out)
        print(f"Store: {live}", file=out)
        print(f"Since: {_minute(since)}", file=out)
        if skip:
            print("The hour would skip: " + skip, file=out)
        elif noted.get("rhymes_unseen"):
            print("Rhymes couldn't be looked for: " + noted["rhymes_unseen"], file=out)
        print("\n── prompt ──\n" + fenced(prompt), file=out)
        return {"dry_run": True, "kind": kind, "skip": skip, "prompt": fenced(prompt), "waiting": waiting,
                **noted}

    hour_id = _gen_ulid()
    record = {
        "id": hour_id, "kind": kind, "started_at": datetime.now(timezone.utc).isoformat(),
        "ended_at": "", "model": "", "status": "", "reason": "", "tokens": None,
        "journal_ids": [], "note_ids": [], "store": "live", "session_id": "", "since": "",
        "waiting": {"handoffs": 0, "captures": 0, "questions": 0}, "discarded_ids": [],
        "handoff": True,
    }
    hours.mkdir(parents=True, exist_ok=True)
    with (hours / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            record.update(status="skipped", reason="Another hour is running.")
            return record
        try:
            records = _records(records_path)
            since = since_for(kind, records)
            record["since"] = since
            if not live.exists():
                record.update(status="failed", reason=f"There is no memory store at {live}.")
                return record
            model = hand_off_model(live, scope, model, kind)
            record["model"] = model
            prompt, waiting, skip, said, noted = _prepare(kind, live, since, scope, model, resolved.agent_id, records)
            record["waiting"] = waiting
            if kind == "dream":
                record["said"] = said
            record.update(noted)
            if skip:
                record.update(status="skipped", reason=skip)
                return record
            # Handed only once it has been written out: an hour whose prompt
            # never left (a closed pipe) hands nothing and moves nothing on.
            out.write(fenced(prompt) + "\n")
            out.flush()
            record.update(status="done", reason="Handed to the agent to take in its own session.")
            return record
        except Exception as exc:
            record.update(status="failed", reason=(
                f"The hand-off hit an error: {type(exc).__name__}: {_line(str(exc))}"
            ))
            return record
        finally:
            if not record["since"]:
                record["since"] = since_for(kind, _records(records_path))
            record["ended_at"] = datetime.now(timezone.utc).isoformat()
            with records_path.open("a") as output:
                output.write(json.dumps(record, ensure_ascii=False) + "\n")
            fcntl.flock(lock, fcntl.LOCK_UN)


def _codex_env(hour_id, config_dir, engine, identity, environ=None) -> dict[str, str]:
    """The environment of a Codex dream's codex process: this one's, without
    what an app or session it was started from gave its own Codex
    (``codex_dream.environment``), the hour's id, the Codex login the dream
    uses (``config_dir``, CODEX_HOME), and for a mind that signs with its
    name MNEMOS_AGENT_MODEL, as ``_hour_env`` sets it."""
    from .codex_dream import environment

    env = environment(dict(os.environ if environ is None else environ))
    env["MNEMOS_HOUR_ID"] = hour_id
    if config_dir is not None:
        env["CODEX_HOME"] = str(Path(config_dir).expanduser())
    if identity != engine and not (env.get("MNEMOS_AGENT_MODEL") or "").strip():
        env["MNEMOS_AGENT_MODEL"] = identity
    return env


def _hour_env(hour_id, config_dir, engine, identity, environ=None) -> dict[str, str]:
    """The environment of the hour's claude process: this one's, less the
    person's own keys and the way to them (``_hour_keeps``), the hour's
    id, the Claude login the hours use (``config_dir``), the endpoint it
    reaches its model through (``endpoint_env``: this environment's own
    first), and, for a mind that signs with its name, MNEMOS_AGENT_MODEL set
    to it unless the operator set one: Mnemos's SessionStart hook reads it
    first, so the hour wakes as itself and not as a guest, and its memory
    server (``_server_env``) signs its writes with it."""
    source = os.environ if environ is None else environ
    env = {name: value for name, value in source.items() if _hour_keeps(name, source)}
    env["MNEMOS_HOUR_ID"] = hour_id
    if config_dir is not None:
        env["CLAUDE_CONFIG_DIR"] = str(Path(config_dir).expanduser())
    env.update(endpoint_env(config_dir, env))
    if identity != engine and not (env.get("MNEMOS_AGENT_MODEL") or "").strip():
        env["MNEMOS_AGENT_MODEL"] = identity
    return env


def _codex_dream(record, *, hour_id, folder, store, scope, agent_id, model, identity, prompt,
                 config_dir, max_seconds, max_tokens):
    """Run a dream through Codex (``codex_dream``) and watch it (``_watch``):
    ``(outcome, guarded)``, or ``(None, False)`` with ``record`` saying why
    when it couldn't start: no codex or mnemos command, or Codex can't run a
    dream walled in, or has no catalog entry for the model. It runs in the
    hour's own folder, where its files are; nothing in the studio is read."""
    from .codex_dream import PREAMBLE

    codex_bin = os.environ.get("MNEMOS_CODEX_BIN") or shutil.which("codex")
    mnemos_bin = os.environ.get("MNEMOS_LIFE_MNEMOS_BIN") or shutil.which("mnemos")
    if not codex_bin or not mnemos_bin:
        record.update(status="failed", reason="The codex command wasn't found." if not codex_bin
                      else "The mnemos command wasn't found.")
        return None, False
    folder.mkdir(exist_ok=True)
    env = _codex_env(hour_id, config_dir, model, identity)
    try:
        mcp, catalog, cmd = _files_and_command("dream", hour_id, folder, store, scope, codex_bin, mnemos_bin,
                                               model, False, env, runner="codex", config_dir=config_dir)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        record.update(status="failed", reason=str(exc) or type(exc).__name__)
        return None, False
    prompt = PREAMBLE + prompt
    (folder / "prompt.md").write_text(prompt)
    (folder / "mcp.json").write_text(json.dumps(mcp, indent=2))
    (folder / "model-catalog.json").write_text(json.dumps(catalog, indent=2))
    try:
        marker = EngramStore(store)
        try:
            marker.mark_lived(agent_id)
        finally:
            marker.close()
    except Exception:
        pass
    return _watch(cmd, folder, env, folder, prompt, max_seconds, max_tokens, model, runner="codex")


def _codex_dry_run(kind, *, resolved, scope, live, hours, records, since, store_copy, config_dir,
                   model, out) -> dict:
    """What a Codex dream would be given and run, printed to ``out``: its
    model, its prompt, its command, its mcp.json and its model catalog.
    Codex is asked whether it can run one walled in, reading only; nothing
    is run with a model and nothing is recorded."""
    from .codex_dream import PREAMBLE

    engine, identity, why = codex_mind(live, scope, model=model)
    if not engine:
        return {"status": "failed", "reason": why}
    prompt, waiting, skip, _said, noted = _prepare(kind, live, since, scope, identity,
                                                   resolved.agent_id, records)
    codex_bin = os.environ.get("MNEMOS_CODEX_BIN") or shutil.which("codex")
    mnemos_bin = os.environ.get("MNEMOS_LIFE_MNEMOS_BIN") or shutil.which("mnemos")
    if not codex_bin or not mnemos_bin:
        return {"status": "failed", "reason": "The codex command wasn't found." if not codex_bin
                else "The mnemos command wasn't found."}
    folder = hours / "dry-run"
    store = folder / "store.db" if store_copy else live
    env = _codex_env("dry-run", config_dir, engine, identity)
    try:
        mcp, catalog, cmd = _files_and_command(kind, "dry-run", folder, store, scope, codex_bin, mnemos_bin,
                                               engine, False, env, runner="codex", config_dir=config_dir)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {"status": "failed", "reason": str(exc) or type(exc).__name__}
    prompt = PREAMBLE + prompt
    print(f"Dry run · {kind} hour · nothing will run", file=out)
    print(f"Model: {engine}", file=out)
    if identity != engine:
        print(f"As: {identity}", file=out)
    print(f"Through: Codex, on its login at {config_dir} (which model served it isn't checked)", file=out)
    print("Online: never (a dream reaches nothing but its memory)", file=out)
    print("Tools: only its memory's own", file=out)
    print(f"Store: {live} ({'a copy would be used' if store_copy else 'live'})", file=out)
    print(f"Since: {_minute(since)}", file=out)
    if skip:
        print("The hour would skip: " + skip, file=out)
    elif noted.get("rhymes_unseen"):
        print("Rhymes couldn't be looked for: " + noted["rhymes_unseen"], file=out)
    print("\n── prompt (stdin) ──\n" + prompt, file=out)
    print("\n── command ──\n" + shlex.join(cmd), file=out)
    print("\n── mcp.json ──\n" + json.dumps(mcp, indent=2), file=out)
    print("\n── model-catalog.json ──\n" + json.dumps(catalog, indent=2), file=out)
    return {"dry_run": True, "kind": kind, "skip": skip, "prompt": prompt, "waiting": waiting, **noted,
            "online": False, "model": engine, "as": identity, "runner": "codex"}


def run_hour(kind: str, *, db_path: str | None = None, agent_id: str | None = None,
             person_id: str | None = None, project_scope: str | None = None,
             dry_run: bool = False, config_dir: str | None = None, store_copy: bool = False,
             max_minutes: float | None = None, max_tokens: int | None = None,
             max_seconds: float | None = None, out=sys.stdout,
             handoff: bool = False, runner: str = "claude-code", model: str | None = None,
             version: str | None = None) -> dict:
    """Run one quiet hour, walled in, and record it; or with ``handoff``
    print it for the agent to take in its own session (``_hand_off``).

    ``version`` is the one version of a model whose hour it is, where each has
    its own (``version_refusal``). It looks back to its own last hour, not
    another's, or it would find only what came in since the one before it; it
    opens with its own words; and it never waits on another's hour.

    ``runner`` is whose command runs it: Claude Code runs all three, Codex
    only the dream (``builtin_refusal``), each by its own name or the one
    the agent table knows it by. ``model`` is the model Codex runs the dream
    with (``codex_mind``), or a hand-off's model line (``hand_off_model``);
    Claude Code's hours take theirs from ``hour_mind``."""
    from .setup.harnesses import get

    harness = get(runner)
    if harness is not None:
        runner = harness.key
    chosen = (model or "").strip() or None
    started_at = datetime.now(timezone.utc).isoformat()
    resolved = resolve_scope(db_path=db_path, agent_id=agent_id, person_id=person_id,
                             project_scope=project_scope)
    scope = {"agent_id": resolved.agent_id, "person_id": resolved.person_id,
             "project_scope": resolved.project_scope}
    live = Path(resolved.db_path).expanduser()
    hours = hours_dir(resolved.agent_id)
    records_path = hours / "hours.jsonl"
    version = (version or "").strip()

    not_its_own = ""
    if version:
        if handoff or runner != "claude-code":
            return {"kind": kind, "id": "", "status": "failed", "reason": (
                "An hour of one version's own runs through Claude Code, so it takes no --handoff and no other --runner.")}
        version = same_version_here(resolved.agent_id, version)
        not_its_own = version_refusal(live, scope, version)
        if not_its_own and (dry_run or version not in state.hour_versions(resolved.agent_id)):
            return {"kind": kind, "id": "", "status": "failed", "reason": not_its_own}
    if handoff:
        return _hand_off(kind, resolved=resolved, scope=scope, live=live, hours=hours,
                         dry_run=dry_run, out=out, model=chosen)
    refusal = builtin_refusal(runner, kind)
    if refusal:
        return {"kind": kind, "id": "", "status": "failed", "reason": refusal}
    codex = runner == "codex"
    if chosen and not codex:
        return {"kind": kind, "id": "", "status": "failed", "reason": (
            "--model chooses the model Codex runs the dream with. Claude Code's hours run the "
            "model MNEMOS_HOUR_MODEL or mnemos hours model names, else their memory's own.")}
    if codex:
        # One login for the whole hour: the check, the catalog and the run.
        config_dir = str(Path(
            config_dir or os.environ.get("CODEX_HOME") or Path.home() / ".codex"
        ).expanduser().absolute())
    max_seconds, max_tokens, unbudgeted = budget(
        kind, max_minutes=max_minutes, max_tokens=max_tokens, max_seconds=max_seconds,
        agent_id=resolved.agent_id, version=version,
    )
    if dry_run:
        if unbudgeted:
            return {"status": "failed", "reason": unbudgeted}
        if not live.exists():
            return {"status": "failed", "reason": f"There is no memory store at {live}."}
        records = _records(records_path, version)
        since = since_for(kind, records)
        if codex:
            return _codex_dry_run(kind, resolved=resolved, scope=scope, live=live, hours=hours,
                                  records=records, since=since, store_copy=store_copy,
                                  config_dir=config_dir, model=chosen, out=out)
        model, identity = hour_mind(live, scope, kind=kind, config_dir=config_dir, version=version)
        online = hour_online(resolved.agent_id, kind, version)
        prompt, waiting, skip, said, noted = _prepare(kind, live, since, scope, identity,
                                                      resolved.agent_id, records,
                                                      online if kind in ONLINE_KINDS else None, version)
        claude_bin = os.environ.get("MNEMOS_CLAUDE_BIN") or shutil.which("claude")
        mnemos_bin = os.environ.get("MNEMOS_LIFE_MNEMOS_BIN") or shutil.which("mnemos")
        if not claude_bin or not mnemos_bin:
            return {"status": "failed", "reason": "The claude command wasn't found." if not claude_bin else "The mnemos command wasn't found."}
        folder = hours / "dry-run"
        store = folder / "store.db" if store_copy else live
        env = _hour_env("dry-run", config_dir, model, identity)
        mcp, settings, cmd = _files_and_command(kind, "dry-run", folder, store, scope, claude_bin, mnemos_bin,
                                                model, online, env)
        named, _allowed = hour_tools(kind, online)
        via = custom_endpoint(env.get("ANTHROPIC_BASE_URL", ""))
        print(f"Dry run · {kind} hour · nothing will run", file=out)
        print(f"Model: {model}" + (" (an hour of its own)" if version else ""), file=out)
        if identity != model:
            print(f"As: {identity}", file=out)
        print("Through: " + (f"the endpoint at {via}" if via else "Claude Code's own login"), file=out)
        print("Online: " + (
            "never (a dream reaches nothing but its memory)" if kind not in ONLINE_KINDS
            else "yes: it can search and read the web" if online
            else "no: the internet is off for this hour"
        ), file=out)
        print("Tools: " + (", ".join(named.split(",")) + ", and its memory's own" if named
                           else "only its memory's own"), file=out)
        print(f"Store: {live} ({'a copy would be used' if store_copy else 'live'})", file=out)
        print(f"Since: {_minute(since)}", file=out)
        if skip:
            print("The hour would skip: " + skip, file=out)
        elif noted.get("rhymes_unseen"):
            print("Rhymes couldn't be looked for: " + noted["rhymes_unseen"], file=out)
        for path in _studio_settings(studio_dir(resolved.agent_id)):
            print(f"Set aside before the hour, into its folder: {path}", file=out)
        print("\n── prompt (stdin) ──\n" + prompt, file=out)
        print("\n── command ──\n" + shlex.join(cmd), file=out)
        print("\n── mcp.json ──\n" + json.dumps(mcp, indent=2), file=out)
        print("\n── settings.json ──\n" + json.dumps(settings, indent=2), file=out)
        return {"dry_run": True, "kind": kind, "skip": skip, "prompt": prompt, "waiting": waiting, **noted,
                "online": online, "model": model, "as": identity}

    hour_id = _gen_ulid()
    folder = hours / hour_id
    # ``online``: whether the hour was given the web; ``web`` comes when it
    # used it (``_watch``).
    record = {
        "id": hour_id, "kind": kind, "started_at": started_at, "ended_at": "", "model": "",
        "status": "", "reason": "", "tokens": None, "journal_ids": [], "note_ids": [],
        "store": "copy" if store_copy else "live", "session_id": "", "since": "",
        "waiting": {"handoffs": 0, "captures": 0, "questions": 0}, "discarded_ids": [],
        "online": False,
    }
    if version:
        record["for"] = record["model"] = version
    if store_copy:
        record["live_store_untouched"] = None
    hours.mkdir(parents=True, exist_ok=True)
    launched = False
    store = live
    with (hours / (f".lock-{version_key(version)}" if version else ".lock")).open("a") as lock:
        locked = False
        try:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except BlockingIOError:
                record.update(status="skipped", reason="Another hour is running.")
                return record
            records = _records(records_path, version)
            since = since_for(kind, records)
            record["since"] = since
            if not_its_own:
                # Scheduled when it could have hours of its own, and it can't
                # now: said where the hours are looked at, not only in a log.
                record.update(status="skipped", reason=not_its_own)
                return record
            if unbudgeted:
                record.update(status="failed", reason=unbudgeted)
                return record
            if not live.exists():
                record.update(status="failed", reason=f"There is no memory store at {live}.")
                return record
            if store_copy:
                folder.mkdir()
                store = folder / "store.db"
                src = _open_read_only(live)
                dst = sqlite3.connect(store)
                try:
                    src.backup(dst)
                    integrity = dst.execute("PRAGMA integrity_check").fetchone()[0]
                finally:
                    dst.close()
                    src.close()
                if integrity != "ok":
                    record.update(status="failed", reason="The store copy failed its integrity check.")
                    return record
            if codex:
                model, identity, why = codex_mind(store, scope, model=chosen)
                if not model:
                    record.update(status="failed", reason=why)
                    return record
                record["runner"] = runner
                # Codex's exec events don't say which model served the run.
                record["model_verified"] = False
            else:
                model, identity = hour_mind(store, scope, kind=kind, config_dir=config_dir, version=version)
            record["model"] = model
            if identity != model:
                record["as"] = identity
            online = hour_online(resolved.agent_id, kind, version)
            record["online"] = online
            prompt, waiting, skip, said, noted = _prepare(kind, store, since, scope, identity, resolved.agent_id,
                                                          records, online if kind in ONLINE_KINDS else None,
                                                          version)
            record["waiting"] = waiting
            if kind == "dream":
                record["said"] = said
            record.update(noted)
            if skip:
                record.update(status="skipped", reason=skip)
                return record
            if codex:
                outcome, guarded = _codex_dream(
                    record, hour_id=hour_id, folder=folder, store=store, scope=scope,
                    agent_id=resolved.agent_id, model=model, identity=identity, prompt=prompt,
                    config_dir=config_dir, max_seconds=max_seconds, max_tokens=max_tokens,
                )
                if outcome is None:
                    return record
                launched = True
                record.update(outcome)
            else:
                claude_bin = os.environ.get("MNEMOS_CLAUDE_BIN") or shutil.which("claude")
                mnemos_bin = os.environ.get("MNEMOS_LIFE_MNEMOS_BIN") or shutil.which("mnemos")
                if not claude_bin or not mnemos_bin:
                    record.update(status="failed", reason="The claude command wasn't found." if not claude_bin else "The mnemos command wasn't found.")
                    return record
                folder.mkdir(exist_ok=True)
                env = _hour_env(hour_id, config_dir, model, identity)
                mcp, settings, cmd = _files_and_command(kind, hour_id, folder, store, scope, claude_bin, mnemos_bin,
                                                        model, online, env)
                (folder / "prompt.md").write_text(prompt)
                (folder / "mcp.json").write_text(json.dumps(mcp, indent=2))
                (folder / "settings.json").write_text(json.dumps(settings, indent=2))
                studio = studio_dir(resolved.agent_id)
                (studio / "worktrees").mkdir(parents=True, exist_ok=True)
                # Nothing in the studio configures Claude Code for this hour, and
                # the record says what was moved aside, one path at a time: a move
                # that fails ends the hour before Claude starts.
                for path in _set_aside(studio, folder):
                    record.setdefault("set_aside", []).append(path)
                # An hour is the agent living: the day counts on its own clock, in
                # the store the hour uses.
                try:
                    marker = EngramStore(store)
                    try:
                        marker.mark_lived(resolved.agent_id)
                    finally:
                        marker.close()
                except Exception:
                    pass
                outcome, guarded = _watch(cmd, studio, env, folder, prompt, max_seconds, max_tokens, model)
                launched = True
                record.update(outcome)
                if record["status"] == "failed" and _unreached(model, env):
                    record["reason"] = (record["reason"] + " " + UNREACHED).strip()
                if record["status"] == "failed" and _unfenced(kind, (folder / "stderr.txt").read_text()):
                    record["reason"] = (record["reason"] + " " + UNFENCED).strip()
            if guarded:
                writer = EngramStore(store)
                try:
                    record["discarded_ids"] = writer.discard_hour_rows(hour_id, **scope)
                finally:
                    writer.close()
            else:
                reader = ReadOnlyEngramStore(store)
                try:
                    record.update(reader.hour_rows(hour_id, **scope))
                    if kind == "dream":
                        record["answered"] = _answered(reader, said)
                finally:
                    reader.close()
            return record
        except Exception as exc:
            record.update(status="failed", reason=(
                f"The runner hit an error: {type(exc).__name__}: {_line(str(exc))}"
            ))
            return record
        finally:
            if not record["since"]:
                record["since"] = since_for(kind, _records(records_path, version))
            if store_copy:
                if launched:
                    try:
                        reader = ReadOnlyEngramStore(live)
                        try:
                            live_rows = reader.hour_rows(hour_id, **scope)
                        finally:
                            reader.close()
                        record["live_store_untouched"] = not live_rows["journal_ids"] and not live_rows["note_ids"]
                    except Exception:
                        pass
                if not launched and store != live:
                    store.unlink(missing_ok=True)
            record["ended_at"] = datetime.now(timezone.utc).isoformat()
            with records_path.open("a") as output:
                output.write(json.dumps(record, ensure_ascii=False) + "\n")
            if locked:
                fcntl.flock(lock, fcntl.LOCK_UN)
