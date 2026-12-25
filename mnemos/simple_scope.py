"""Scope resolution for simple mode: who, with whom, where, and which store.

Extracted from simple_runtime so identity negotiation can be reasoned
about (and tested) apart from the runtime that uses it. The precedence
is always: explicit arguments > environment > config file > defaults.
"""

from __future__ import annotations

import os
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

from .config.loader import load_config


def _slugify(value: str, fallback: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", value.strip().lower()).strip("-")
    return clean or fallback


# The project scope must never be inferred from the process working
# directory. An MCP server's cwd is an accident of how the client spawned
# it — Claude Code starts it in the open project, Claude Desktop somewhere
# else entirely — so a cwd-derived scope silently partitions one agent's
# memory by launch location. Continuity written from one directory then
# becomes invisible from another while every layer still reports success.
# Scope is identity, not location: it changes only when asked to.
DEFAULT_PROJECT_SCOPE = "global"


@dataclass(frozen=True)
class MnemosScope:
    """Resolved identity and storage scope for simple mode."""

    agent_id: str
    person_id: str
    project_scope: str
    db_path: str


def named_in_the_environment(name: str) -> str:
    """A setting of Mnemos's as the environment has it, or "".

    Inside a host that hands the settings out (Hermes) it is asked of the host,
    which answers for the profile that is speaking. One gateway can serve
    several profiles, and its own environment is the one it was started for: a
    MNEMOS_DB_PATH read there was the memory of every profile that named none."""
    from .llm import _find_env_key, host_secrets_active

    if host_secrets_active():
        return _find_env_key(name)[0]
    return os.environ.get(name, "")


# Whether this process has said its config couldn't be read (``resolve_scope``).
_SAID_CONFIG_PROBLEM = False


def config_path() -> Path:
    """Mnemos's config file, where ``load_config`` reads it."""
    return Path.home() / ".mnemos" / "config.json"


def config_problem() -> str:
    """Why Mnemos's config can't be read, as the error says it, or ``""``
    when it can (or there is none). ``mnemos doctor`` prints it."""
    try:
        load_config()
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
    return ""


def _config_or_defaults() -> dict:
    """The config, or ``{}`` when it can't be read. Falling back keeps every
    command working, but a config that is never applied must not be silent:
    the agent id, store and settings in it are all ignored. So it's said once
    per process, on stderr, and `mnemos doctor` reports it."""
    global _SAID_CONFIG_PROBLEM
    try:
        return load_config()
    except Exception as exc:
        if not _SAID_CONFIG_PROBLEM:
            _SAID_CONFIG_PROBLEM = True
            try:
                print(
                    f"[mnemos] {config_path()} can't be read ({type(exc).__name__}: {exc}); "
                    "using the defaults, so nothing in it applies. mnemos doctor shows it.",
                    file=sys.stderr,
                )
            except Exception:
                pass
        return {}


def agent_id_source(agent_id: str | None = None) -> str:
    """Where the agent id ``resolve_scope`` picks comes from: "given" (an
    argument or flag), "environment" (MNEMOS_AGENT_ID), "config", or
    "default" when none of them set one."""
    if agent_id:
        return "given"
    if named_in_the_environment("MNEMOS_AGENT_ID"):
        return "environment"
    if str(_config_or_defaults().get("agent_id", "")):
        return "config"
    return "default"


def resolve_scope(
    *,
    db_path: str | None = None,
    agent_id: str | None = None,
    person_id: str | None = None,
    project_scope: str | None = None,
) -> MnemosScope:
    """Resolve Mnemos identity from explicit args, env, config, then defaults."""

    config = _config_or_defaults()

    resolved_agent = _slugify(
        agent_id
        or named_in_the_environment("MNEMOS_AGENT_ID")
        or str(config.get("agent_id", ""))
        or "mnemos-agent",
        "mnemos-agent",
    )
    resolved_person = _slugify(
        person_id
        or named_in_the_environment("MNEMOS_PERSON_ID")
        or str(config.get("person_id", ""))
        or str(config.get("user_name", ""))
        or "user",
        "user",
    )
    resolved_project = _slugify(
        project_scope
        or named_in_the_environment("MNEMOS_PROJECT_SCOPE")
        or str(config.get("project_scope", ""))
        or DEFAULT_PROJECT_SCOPE,
        DEFAULT_PROJECT_SCOPE,
    )

    explicit_db = db_path or named_in_the_environment("MNEMOS_DB_PATH")
    if explicit_db:
        resolved_db = explicit_db
    else:
        store_config = config.get("store", {}) if isinstance(config.get("store"), dict) else {}
        configured = store_config.get("db_path")
        if configured and configured != "~/.mnemos/memory.db":
            resolved_db = str(configured)
        else:
            resolved_db = f"~/.mnemos/{resolved_agent}.db"

    return MnemosScope(
        agent_id=resolved_agent,
        person_id=resolved_person,
        project_scope=resolved_project,
        db_path=resolved_db,
    )


def command_for(scope: MnemosScope, *words: str, elsewhere: bool = False) -> str:
    """A ``mnemos`` command for one agent's memory, as short as it can be: the
    agent and the store named only where the defaults would reach another.
    ``elsewhere``: for the person's own terminal, which may not have what this
    process's environment says, so both are named when that says either."""

    parts = ["mnemos"]
    store = str(Path(scope.db_path).expanduser())
    both = ["--agent-id", scope.agent_id, "--db-path", store]
    try:
        if elsewhere and any(map(named_in_the_environment, ("MNEMOS_AGENT_ID", "MNEMOS_DB_PATH"))):
            return shlex.join([*parts, *both, *words])
        if scope.agent_id != resolve_scope().agent_id:
            parts += both[:2]
        own = Path(resolve_scope(agent_id=scope.agent_id).db_path).expanduser().resolve()
        if Path(store).resolve() != own:
            parts += both[2:]
    except Exception:
        parts = ["mnemos", *both]
    return shlex.join([*parts, *words])


# The advanced MCP tools historically declared these literals as their
# parameter defaults. They were never real scopes — they are what a tool
# signature says when the caller did not choose. Treating them as
# "unspecified" is what lets both tool surfaces resolve through
# resolve_scope() and land in the same partition.
_UNSPECIFIED = {
    "agent_id": {"", "default"},
    "person_id": {"", "user"},
    "project_scope": {"", "global"},
}


def resolve_tool_scope(
    agent_id: str = "",
    person_id: str = "",
    project_scope: str = "",
    *,
    db_path: str | None = None,
) -> MnemosScope:
    """Resolve an MCP tool call's scope, honouring only deliberate arguments.

    The advanced tool surface and the simple tool surface used to disagree:
    simple resolved through ``resolve_scope`` while advanced took the literal
    defaults ``default``/``user``/``global``. One wrote continuity the other
    could not read. Routing both through here keeps a single answer to
    "whose memory, about whom, on what".
    """

    return resolve_scope(
        db_path=db_path,
        agent_id=None if agent_id in _UNSPECIFIED["agent_id"] else agent_id,
        person_id=None if person_id in _UNSPECIFIED["person_id"] else person_id,
        project_scope=(
            None if project_scope in _UNSPECIFIED["project_scope"] else project_scope
        ),
    )
