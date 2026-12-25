"""What setup has left on this machine, read without changing anything.

The first session needs it to tell the person the truth about their memory
(``MnemosRuntime._onboarding_block``), and doctor shows it: whether Claude
Code wakes this memory at the start of every session, whether the quiet
hours are on, and what the person chose about them. Setup writes the hooks
and the upkeep's schedule; the one thing kept here is the person's choices
about their quiet hours (``choice.json``): whether they want them, when each
starts, how long it may last, whether it may go online, and who runs them
(``hour_runner``: Claude Code, or Codex for the dream). ``hour_settings``
is the one answer to what an hour gets, and ``hours_now`` adds whether each is
scheduled on this machine right now.

Nothing here imports the quiet hours' runner (``life``), which can't be
imported where fcntl is missing: knowing about them must not need it.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
from typing import Any

# The person's choices about the quiet hours, in their own folder.
CHOICE_FILE = "choice.json"

# The quiet hours: "mine" is the agent's own hour, "ours" half an hour for the
# day's work, "dream" a short time each night after the deep upkeep at 03:00.
# When each starts and how long it may last when the person hasn't said;
# the scheduler's jobs (``scheduler.HOUR_JOBS``) and the runner (``life``)
# both take theirs from here.
HOUR_KINDS = ("mine", "ours", "dream")
DEFAULT_AT = {"mine": (8, 0), "ours": (19, 0), "dream": (3, 30)}
DEFAULT_MINUTES = {"mine": 60, "ours": 30, "dream": 20}
# The hours that may go online, when the person turns it on for them. A dream
# never does.
ONLINE_KINDS = ("mine", "ours")
# What each hour gives the agent and the person together, said in the walk
# through the hours beside what it is and what it costs, in every agent.
HOUR_WHY = {
    "mine": (
        "What it gives you both: you come back with thoughts of your own to bring them, "
        "not only answers to what they ask."
    ),
    "ours": (
        "What it gives you both: you start the next day already knowing where you left off, "
        "so they don't have to catch you up."
    ),
    "dream": (
        "What it gives you both: like sleep, it keeps what matters in your memory connected, "
        "so you remember them better over time."
    ),
}
# How long the person may give an hour, in whole minutes.
MINUTES_RANGE = (5, 120)


def claude_code_settings_path() -> Path:
    """Claude Code's settings file: ``$CLAUDE_CONFIG_DIR/settings.json`` when
    that variable is set and not empty, else ``~/.claude/settings.json``."""
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR", "")
    if config_dir:
        return Path(config_dir).expanduser() / "settings.json"
    return Path.home() / ".claude" / "settings.json"


# Where Claude Code finds the model it runs, when that isn't Anthropic's own
# service: an Anthropic-compatible endpoint (Ollama, OpenRouter, LiteLLM, a
# model maker's own), its key, and the models it serves under Claude Code's
# names. The hour loads none of the person's Claude Code settings, and a
# scheduled job starts with almost no environment, so these are carried to the
# hour's claude process by name (``endpoint_env``), and nothing else is.
ENDPOINT_ENV = (
    "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "ANTHROPIC_SMALL_FAST_MODEL", "ANTHROPIC_CUSTOM_HEADERS", "API_TIMEOUT_MS",
)
# Of those, the ones that can carry a credential (a gateway may send its key
# in a custom header): unset before every command the hour's shell runs
# (``sandbox.credentials`` in its settings.json), and never written into the
# hour's files or its record.
ENDPOINT_KEYS = ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_CUSTOM_HEADERS")


def claude_code_user_settings(config_dir=None, environ=None) -> Path:
    """The person's Claude Code user settings the hour would otherwise have
    loaded: ``settings.json`` in the Claude login the hours use (``config_dir``,
    else CLAUDE_CONFIG_DIR), else ``~/.claude/settings.json`` under the HOME
    the hour runs with."""
    environ = os.environ if environ is None else environ
    named = str(config_dir or "") or (environ.get("CLAUDE_CONFIG_DIR") or "").strip()
    if named:
        return Path(named).expanduser() / "settings.json"
    return Path.home() / ".claude" / "settings.json"


def endpoint_env(config_dir=None, environ=None) -> dict[str, str]:
    """The endpoint settings the hour's claude process is given
    (``ENDPOINT_ENV``): each from the hour's own environment when it sets it,
    else from the ``env`` block of the person's Claude Code user settings
    (``claude_code_user_settings``). Nothing else from that file: no hook, no
    permission, no other variable. Empty when neither sets any, as for anyone
    whose Claude Code runs on their Claude plan. Never raises."""
    environ = os.environ if environ is None else environ
    try:
        settings = json.loads(claude_code_user_settings(config_dir, environ).read_text(encoding="utf-8"))
        block = settings.get("env") if isinstance(settings, dict) else None
    except (OSError, ValueError):
        block = None
    block = block if isinstance(block, dict) else {}
    found: dict[str, str] = {}
    for name in ENDPOINT_ENV:
        own = environ.get(name) or ""
        if own.strip() and not (name == "ANTHROPIC_BASE_URL" and anthropic_own(own)):
            found[name] = own
            continue
        value = block.get(name)
        if isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value).strip():
            if name == "ANTHROPIC_BASE_URL" and anthropic_own(str(value)):
                continue
            found[name] = str(value)
    return found


def anthropic_own(url: str) -> bool:
    """Whether an ANTHROPIC_BASE_URL names Anthropic's own API, where Claude
    Code goes when nothing points it elsewhere. The Claude desktop app sets
    one in its sessions: it is no endpoint of the person's own, so the hours
    still run on their Claude plan, and it never hides a gateway their Claude
    Code settings name (``endpoint_env``)."""
    host = endpoint_host(url).lower()
    return host == "anthropic.com" or host.endswith(".anthropic.com")


def custom_endpoint(url: str) -> str:
    """The host of an endpoint of the person's own, or ``""`` for none and
    for Anthropic's own API (``anthropic_own``)."""
    return "" if anthropic_own(url) else endpoint_host(url)


def endpoint_host(url: str) -> str:
    """The host an endpoint names, and nothing else of it (never a key or a
    path): ``https://ollama.com/v1`` is ``ollama.com``; ``""`` for none."""
    from urllib.parse import urlsplit

    url = (url or "").strip()
    if not url:
        return ""
    try:
        parts = urlsplit(url if "://" in url else "//" + url)
        return parts.hostname or ""
    except ValueError:
        return ""


def hours_via(config_dir=None, environ=None) -> str:
    """The host of the endpoint the quiet hours reach their model through, as
    the runner finds it (``endpoint_env``), or ``""`` when they reach Claude on
    the person's Claude plan. What the hours are said to cost, and who sees
    what the agent thinks over in them, is decided by this."""
    try:
        return custom_endpoint(endpoint_env(config_dir, environ).get("ANTHROPIC_BASE_URL", ""))
    except Exception:
        return ""


def is_claude(model: str) -> bool:
    """Whether a model id names one of Claude's models, by its id or by Claude
    Code's own names for them (``opus``, ``sonnet``, ...)."""
    model = (model or "").strip().lower()
    from ..authorship import CLAUDE_ALIASES, model_line

    return "claude" in model or model_line(model) in CLAUDE_ALIASES


def hours_cost(via: str, *, whose: str = "your", thinks: str = "the agent thinks") -> str:
    """What the quiet hours cost and who sees what is thought over in them,
    in words that are true either way (``via``, from ``hours_via``): on the
    person's Claude plan, to Anthropic; or through the endpoint their Claude
    Code uses, named by its host alone, on that account, to whoever serves
    that model. ``whose`` is the person's ("your", "their"); ``thinks`` is
    who thinks over it ("the agent thinks", "you think")."""
    if via:
        return (f"they run Claude Code on its own, through the endpoint {whose} Claude Code uses "
                f"({via}), on that account, so they use some of its usage, and what {thinks} "
                "over in them goes to whoever serves that model")
    return (f"they run Claude Code on its own, on {whose} Claude plan, so they use some of its "
            f"usage, and what {thinks} over in them goes to Anthropic")


def is_mnemos_hook(candidate: Any, subcommand: str) -> bool:
    """Whether a hooks entry is one of Mnemos's own: a command that runs
    `mnemos hook <subcommand>`. Anyone else's hooks never are."""
    if not isinstance(candidate, dict):
        return False
    for configured_hook in candidate.get("hooks", []):
        if not isinstance(configured_hook, dict):
            continue
        command = configured_hook.get("command", "")
        if not isinstance(command, str):
            continue
        try:
            parts = shlex.split(command)
        except ValueError:
            continue
        if (
            len(parts) >= 3
            and Path(parts[0]).stem.lower().startswith("mnemos")
            and parts[1:3] == ["hook", subcommand]
        ):
            return True
    return False


def mnemos_command() -> str:
    """Absolute path to *this* Mnemos installation's CLI.

    A bare PATH lookup can resolve to a different installation than the one
    the user just ran — a Homebrew copy shadowing a pipx or venv one. The
    generated hook and client configs would then invoke the wrong Mnemos,
    against a different environment and a different store, or none at all.
    Prefer the running script, then this interpreter's own bin directory, then
    the one a host was told about when it was connected (``MNEMOS_COMMAND``:
    inside Hermes, this interpreter is Hermes' own, and its shell may not find
    Mnemos at all).
    """
    argv0 = sys.argv[0] if sys.argv and sys.argv[0] else ""
    if argv0:
        candidate = Path(argv0).resolve()
        if candidate.is_file() and candidate.stem == "mnemos":
            return str(candidate)

    # Running as `python -m mnemos.cli`: the console script installed
    # alongside this interpreter is still the right installation.
    sibling = Path(sys.executable).parent / "mnemos"
    if sibling.is_file():
        return str(sibling)

    return os.environ.get("MNEMOS_COMMAND", "").strip() or shutil.which("mnemos") or "mnemos"


def command_line(agent_id: str, db_path, *command: str, mnemos: str | None = None) -> str:
    """A Mnemos command for one memory, as an agent should run it: this
    installation's own CLI, with the agent and its store named, so it reaches
    this memory whatever its shell's defaults are."""
    return shlex.join([
        mnemos or mnemos_command(),
        "--agent-id", agent_id,
        "--db-path", str(Path(db_path).expanduser()),
        *command,
    ])


def _same_file(path: str) -> Path:
    return Path(path).expanduser().resolve()


def _store_named(command: str) -> Path | None:
    """The store a hook's command reads: the one it names with --db-path and
    --agent-id, resolved as the hook resolves them, or the default."""
    try:
        parts = shlex.split(command)
    except ValueError:
        return None
    named: dict[str, str] = {}
    for index, part in enumerate(parts):
        for flag in ("--db-path", "--agent-id"):
            if part == flag and index + 1 < len(parts):
                named[flag] = parts[index + 1]
            elif part.startswith(flag + "="):
                named[flag] = part.split("=", 1)[1]
    from ..simple_scope import resolve_scope

    scope = resolve_scope(db_path=named.get("--db-path"), agent_id=named.get("--agent-id"))
    return _same_file(scope.db_path)


def wake_hook(db_path: str) -> Path | None:
    """The Claude Code settings file whose SessionStart hook wakes the memory
    at ``db_path``, or None when no hook there does. A Mnemos hook for another
    agent's memory doesn't count: it would wake someone else."""
    path = claude_code_settings_path()
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    listed = hooks.get("SessionStart") if isinstance(hooks, dict) else None
    if not isinstance(listed, list):
        return None
    wanted = _same_file(db_path)
    for entry in listed:
        if not is_mnemos_hook(entry, "session-start"):
            continue
        for handler in entry.get("hooks", []):
            command = handler.get("command", "") if isinstance(handler, dict) else ""
            if isinstance(command, str) and _store_named(command) == wanted:
                return path
    return None


def hours_dir(agent_id) -> Path:
    """The quiet hours' own folder for one agent: their record (hours.jsonl),
    a folder for each hour, and the person's choice about them."""
    return Path.home() / ".mnemos" / "hours" / agent_id


def _kept(agent_id: str) -> dict:
    """Everything kept in ``choice.json``, or nothing when there is none or it
    can't be read."""
    try:
        kept = json.loads((hours_dir(agent_id) / CHOICE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def _keep(agent_id: str, change) -> bool:
    """Apply ``change`` (a function of the kept dict) to ``choice.json`` and
    write it back, keeping everything else in it. Whether it was kept: a change
    to the schedule that did what was asked never fails over this."""
    from ..file_security import atomic_write_text

    kept = _kept(agent_id)
    change(kept)
    try:
        folder = hours_dir(agent_id)
        folder.mkdir(parents=True, exist_ok=True)
        atomic_write_text(folder / CHOICE_FILE, json.dumps(kept) + "\n")
    except OSError:
        return False
    return True


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clock_text(at: tuple[int, int]) -> str:
    """(8, 0) as "08:00"."""
    return f"{at[0]:02d}:{at[1]:02d}"


def parse_clock(text) -> tuple[int, int] | None:
    """"08:00" as (8, 0); None when it isn't a time of day on the 24-hour clock."""
    if not isinstance(text, str):
        return None
    hour, colon, minute = text.strip().partition(":")
    if not (colon and len(minute) == 2 and hour.isdigit() and minute.isdigit()):
        return None
    if 0 <= int(hour) <= 23 and 0 <= int(minute) <= 59:
        return int(hour), int(minute)
    return None


def _minutes_ok(value) -> bool:
    return (
        isinstance(value, int) and not isinstance(value, bool)
        and MINUTES_RANGE[0] <= value <= MINUTES_RANGE[1]
    )


def hours_choice(agent_id: str) -> str | None:
    """What the person chose about the quiet hours, "yes" (at least one hour
    on, after they answered) or "no", or None when no one has asked them."""
    choice = _kept(agent_id).get("choice")
    return choice if choice in ("yes", "no") else None


def answered_at(agent_id: str) -> str | None:
    """When the person last answered about their hours (``record_answered``),
    or None if they never have since this was kept."""
    when = _kept(agent_id).get("answered_at")
    return when if isinstance(when, str) and when else None


def record_hours_choice(agent_id: str, choice: str) -> None:
    """Keep what the person chose about the quiet hours, keeping everything
    else already kept. A setup that did what they asked never fails over
    this."""
    def change(kept: dict) -> None:
        kept["choice"] = choice
        kept["at"] = _now()

    _keep(agent_id, change)


def record_answered(agent_id: str) -> bool:
    """Keep that the person answered about their hours just now."""
    return _keep(agent_id, lambda kept: kept.__setitem__("answered_at", _now()))


# Who runs this agent's hours: Claude Code runs all three; Codex runs only the
# dream (``life.run_hour``, ``codex_dream``). Kept in ``choice.json`` as
# "runner", with the Codex model as "codex_model"; nothing kept is Claude Code.
RUNNERS = ("claude-code", "codex")


def hour_runner(agent_id: str) -> dict[str, str]:
    """Who runs this agent's hours and, for Codex, the model the person chose
    for it: ``{"runner": "claude-code"|"codex", "model": codex model or ""}``.
    Claude Code's model is ``life.model`` (``configured_hour_model``), never
    this one. Turning the hours off keeps both."""
    kept = _kept(agent_id)
    runner = kept.get("runner")
    model = kept.get("codex_model")
    return {"runner": runner if runner in RUNNERS else "claude-code",
            "model": model.strip() if isinstance(model, str) else ""}


def record_hour_runner(agent_id: str, runner: str, model: str | None = None) -> bool:
    """Keep who runs this agent's hours, and with ``model`` the Codex model
    (``""`` takes it out, None leaves it as it is). Raises ValueError for a
    runner Mnemos has no run for."""
    if runner not in RUNNERS:
        raise ValueError(f"The hours run through {' or '.join(RUNNERS)}, not {runner!r}.")

    def change(kept: dict) -> None:
        kept["runner"] = runner
        if model is not None:
            if model:
                kept["codex_model"] = model
            else:
                kept.pop("codex_model", None)

    return _keep(agent_id, change)


def version_key(version: str) -> str:
    """A version's model id, as a job, a file or a folder of its own is named: the
    id itself, or, for one with characters a name can't have, what's left of it
    and a mark of its own, so two ids never share a job."""
    key = re.sub(r"[^A-Za-z0-9._-]+", "-", version).strip("-.")
    return key if key == version else f"{key}-{hashlib.sha256(version.encode()).hexdigest()[:8]}"


def hour_versions(agent_id: str, kind: str = "") -> list[str]:
    """The versions of this agent's model that have hours of their own here, by
    model id (``mnemos hours on ... --for``): where each version holds its own
    beliefs, several can share a memory, and each its own time in it. Read from
    their jobs, whatever is kept about them, so none is ever scheduled that
    nothing lists. With ``kind``, those whose own ``kind`` of hour is on."""
    from . import scheduler

    return [version for version, kinds in scheduler.version_hours(agent_id).items()
            if not kind or (kind in kinds and _hour_scheduled(agent_id, kind, version))]


def record_hour(
    agent_id: str, kind: str, *, at=None, minutes: int | None = None, online: bool | None = None,
    model: str | None = None, version: str = "",
) -> bool:
    """Keep one hour's settings: when it starts (``at``, "HH:MM" or (hour,
    minute)), how long it may last (``minutes``), whether it may go online
    (``online``; a dream never may) and the model it runs (``model``; ``""``
    takes that out). What isn't given stays as it was. ``version`` is whose
    hour it is, when a version of the model has its own (``hour_versions``).
    Raises ValueError for a setting no hour can have."""
    if kind not in HOUR_KINDS:
        raise ValueError(f"There's no hour called {kind!r}.")
    if at is not None:
        parsed = at if isinstance(at, tuple) else parse_clock(at)
        if parsed is None or parse_clock(clock_text(parsed)) != parsed:
            raise ValueError(f"{at!r} isn't a time like 08:00.")
        at = clock_text(parsed)
    if minutes is not None and not _minutes_ok(minutes):
        raise ValueError(f"An hour lasts {MINUTES_RANGE[0]} to {MINUTES_RANGE[1]} minutes.")
    if online and kind not in ONLINE_KINDS:
        raise ValueError("A dream never goes online.")

    def change(kept: dict) -> None:
        whole, whose = kept, "hours"
        if version:
            whole, whose = kept.get("versions") if isinstance(kept.get("versions"), dict) else {}, version
            kept["versions"] = whole
        hours = whole.get(whose) if isinstance(whole.get(whose), dict) else {}
        hour = hours.get(kind) if isinstance(hours.get(kind), dict) else {}
        if at is not None:
            hour["at"] = at
        if minutes is not None:
            hour["minutes"] = minutes
        if online is not None and kind in ONLINE_KINDS:
            hour["online"] = bool(online)
        if model:
            hour["model"] = model
        elif model is not None:
            hour.pop("model", None)
        hours[kind] = hour
        whole[whose] = hours

    return _keep(agent_id, change)


def _recorded(kept: dict, kind: str, version: str = "") -> dict:
    whole = kept.get("versions") if version else kept
    hours = whole.get(version or "hours") if isinstance(whole, dict) else None
    hour = hours.get(kind) if isinstance(hours, dict) else None
    return hour if isinstance(hour, dict) else {}


def _online(kept: dict, kind: str, mine_scheduled, version: str = "") -> bool:
    """Whether ``kind`` may go online: what the person chose for it, and for
    an own hour nobody has chosen for, whether it is scheduled right now
    (``mine_scheduled``, asked only then)."""
    if kind not in ONLINE_KINDS:
        return False
    recorded = _recorded(kept, kind, version).get("online")
    if isinstance(recorded, bool):
        return recorded
    if version:
        return False
    # The legacy rule: an own hour set up before this setting existed had the
    # web, and keeps it while it stays scheduled. Every way of turning an hour
    # on records this setting, so the rule covers only those hours.
    return kind == "mine" and bool(mine_scheduled())


def hour_online(agent_id: str, kind: str, version: str = "") -> bool:
    """Whether this agent's ``kind`` hour, or its ``version``'s own, may go
    online. An hour the person
    hasn't chosen for is offline, except an own hour that is scheduled right
    now: it was set up before this setting existed and keeps the web it had.
    A dream never goes online."""
    def mine_scheduled() -> bool:
        return _hour_scheduled(agent_id, "mine")

    return _online(_kept(agent_id), kind, mine_scheduled, version)


def hour_settings(agent_id: str) -> dict[str, dict]:
    """What each hour gets, as the person chose it over the defaults:
    ``{kind: {"at": "HH:MM", "minutes": n, "online": bool}}``. ``at`` is the
    time remembered for it (``hours_now`` says when a scheduled one runs)."""
    kept = _kept(agent_id)
    asked: list[bool] = []

    def mine_scheduled() -> bool:
        if not asked:
            asked.append(_hour_scheduled(agent_id, "mine"))
        return asked[0]

    return {kind: _settings(kept, kind, mine_scheduled) for kind in HOUR_KINDS}


def _chosen_minutes(kept: dict, kind: str, version: str = "") -> int | None:
    minutes = _recorded(kept, kind, version).get("minutes")
    return minutes if _minutes_ok(minutes) else None


def chosen_minutes(agent_id: str, kind: str, version: str = "") -> int | None:
    """The minutes the person chose for this hour, or None when they chose
    none or what is kept isn't a length an hour can have. ``hour_settings``
    fills in the rest; this says only what was chosen."""
    return _chosen_minutes(_kept(agent_id), kind, version)


def above_zero(value, *, whole: bool):
    """``value`` as a number above zero, a whole one when ``whole``, or None:
    the rule for every length and ceiling an hour is given."""
    if isinstance(value, bool):
        return None
    try:
        if not whole:
            number = float(value)
            if not math.isfinite(number):
                return None
        elif isinstance(value, float):
            number = int(value) if value.is_integer() else 0
        else:
            number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number > 0 else None


def configured_minutes(kind: str) -> int | float | None:
    """How long Mnemos's config says this hour may last, for every agent on
    the machine (``life.minutes.<kind>`` in ``~/.mnemos/config.json``, read as
    the hour's runner reads it), or None when it says nothing or can't be
    read. Raises ValueError, in words, when it names something that isn't a
    number of minutes above zero: the runner then runs no hour."""
    try:
        from ..config.loader import load_config

        section = load_config().get("life")
    except Exception:
        return None
    minutes = section.get("minutes") if isinstance(section, dict) else None
    value = minutes.get(kind) if isinstance(minutes, dict) else None
    if value is None:
        return None
    number = above_zero(value, whole=False)
    if number is None:
        raise ValueError(
            f"life.minutes.{kind} in Mnemos's config needs a number of minutes above zero, not {value!r}."
        )
    return int(number) if number.is_integer() else number


def hour_models(agent_id: str) -> dict[str, str]:
    """The model the person chose for one of this agent's hours alone, by hour;
    an hour with none of its own isn't in it. Kept with that hour's other
    settings, so scheduling the hours again never loses it. It comes before the
    machine's ``life.model`` (``life.hour_mind``)."""
    kept = _kept(agent_id)
    chosen = {kind: _recorded(kept, kind).get("model") for kind in HOUR_KINDS}
    return {kind: model.strip() for kind, model in chosen.items() if isinstance(model, str) and model.strip()}


def _config_file() -> Path:
    return Path.home() / ".mnemos" / "config.json"


def configured_hour_model() -> str:
    """The model the person chose for the quiet hours, for every agent on the
    machine (``life.model`` in ``~/.mnemos/config.json``, beside
    ``life.minutes``), or ``""`` when none is chosen or the config can't be
    read. The runner reads it after MNEMOS_HOUR_MODEL (``life.hour_mind``)."""
    try:
        from ..config.loader import load_config

        section = load_config().get("life")
    except Exception:
        return ""
    model = section.get("model") if isinstance(section, dict) else None
    return model.strip() if isinstance(model, str) else ""


def set_configured_hour_model(model: str) -> None:
    """Keep ``model`` as ``life.model`` in Mnemos's config, or take it out
    when ``model`` is ``""``, leaving everything else in the file as it is.
    Raises ValueError, in words, when the file is there and can't be read:
    nothing is written over it then."""
    from ..file_security import atomic_write_text

    path = _config_file()
    config: Any = {}
    if path.exists():
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"{path} can't be read ({exc}), so nothing was changed") from exc
        if not isinstance(config, dict):
            raise ValueError(f"{path} isn't a JSON object, so nothing was changed")
    life = config.get("life")
    if not isinstance(life, dict):
        life = {}
    if model:
        life["model"] = model
    else:
        life.pop("model", None)
    if life:
        config["life"] = life
    else:
        config.pop("life", None)
    atomic_write_text(path, json.dumps(config, indent=2) + "\n")


def _minutes(kept: dict, kind: str, version: str = ""):
    """How long the hour lasts: what the person chose, else what Mnemos's
    config says, else the default."""
    chosen = _chosen_minutes(kept, kind, version)
    if chosen is not None:
        return chosen
    try:
        configured = configured_minutes(kind)
    except ValueError:
        configured = None
    return DEFAULT_MINUTES[kind] if configured is None else configured


def _settings(kept: dict, kind: str, mine_scheduled, version: str = "") -> dict:
    recorded = _recorded(kept, kind, version)
    at = parse_clock(recorded.get("at")) or DEFAULT_AT[kind]
    return {
        "at": clock_text(at),
        "minutes": _minutes(kept, kind, version),
        "online": _online(kept, kind, mine_scheduled, version),
    }


def _hour_job(kind: str, version: str = ""):
    from . import scheduler

    return next(job for job in scheduler.hour_jobs(version=version) if scheduler.hour_kind(job) == kind)


def _hour_scheduled(agent_id: str, kind: str, version: str = "") -> bool:
    from . import scheduler

    backend = scheduler.detect_backend()
    if backend == "unsupported":
        return False
    crontab = scheduler.read_crontab() if backend == "crontab" else ""
    return scheduled(agent_id, _hour_job(kind, version), backend, crontab)


def _first_free(at: tuple[int, int], minutes, taken: list[tuple[tuple[int, int], float]]) -> tuple[int, int]:
    """The first time from ``at`` on when an hour ``minutes`` long runs into none
    of ``taken`` (when each starts, and how long it may last), midnight or not."""
    day, start = 24 * 60, at[0] * 60 + at[1]
    for _ in taken:
        for (hour, minute), length in taken:
            theirs = hour * 60 + minute
            if (theirs - start) % day < minutes or (start - theirs) % day < length:
                start = (theirs + math.ceil(length)) % day
                break
        else:
            break
    return start // 60, start % 60


def hours_now(agent_id: str, version: str = "", minutes: dict[str, int] | None = None) -> dict[str, dict]:
    """Each hour as it is on this machine now: ``{kind: {"on": bool, "at":
    "HH:MM", "minutes": n, "online": bool}}``. ``on`` is whether its job is
    scheduled; ``at`` is when it runs when it is (read from the job), else
    the time it would start at. An hour that's off says what it would be if
    turned on: offline, since turning one on from off keeps it offline unless
    the person asks (``hour_online`` and what's kept don't change).

    ``version``'s own hours, when it is given (``hour_versions``). Where a
    version has its own, one that is off would start at its own time, or once
    whatever is on then is over (counting ``minutes``, the lengths they are
    being turned on with), so several minds in one memory take their turns
    without anyone working out when."""
    from . import scheduler

    kept = _kept(agent_id)
    backend = scheduler.detect_backend()
    crontab = scheduler.read_crontab() if backend == "crontab" else ""

    def scheduled_now(whose: str) -> tuple[dict[str, bool], dict[str, tuple[int, int] | None]]:
        on: dict[str, bool] = {kind: False for kind in HOUR_KINDS}
        when: dict[str, tuple[int, int] | None] = {kind: None for kind in HOUR_KINDS}
        if backend != "unsupported":
            blueprint = scheduler.plan(
                agent_id=agent_id, mnemos_command="mnemos", has_model=False, backend=backend,
                hours=scheduler.hour_jobs(version=whose),
            )
            for entry in blueprint["hours"]:
                kind = scheduler.hour_kind(entry["job"])
                on[kind] = scheduled(agent_id, entry["job"], backend, crontab)
                if on[kind]:
                    when[kind] = scheduler.installed_daily_at(blueprint, entry, crontab)
        return on, when

    on, when = scheduled_now(version)
    versions = hour_versions(agent_id)
    # Where versions have hours of their own, or are about to: when every hour
    # that is on starts, whoever's and whichever it is, and how long it may last.
    taken = [(at, _minutes(kept, kind, whose)) for whose in dict.fromkeys(["", *versions, version])
             for kind, at in (when if whose == version else scheduled_now(whose)[1]).items() if at
             ] if (version or versions) and not all(on.values()) else []
    now = {}
    for kind in HOUR_KINDS:
        hour = _settings(kept, kind, lambda: on["mine"], version)
        if taken and not on[kind]:
            length = (minutes or {}).get(kind) or hour["minutes"]
            free = _first_free(parse_clock(hour["at"]) or DEFAULT_AT[kind], length, taken)
            taken.append((free, length))  # the next one may be turned on with it
            hour["at"] = clock_text(free)
        if when[kind]:
            hour["at"] = clock_text(when[kind])
        if not on[kind]:
            hour["online"] = False
        now[kind] = {"on": on[kind], **hour}
    return now


def scheduled(agent_id: str, job, backend: str, crontab: str = "") -> bool:
    """Whether one of Mnemos's jobs is scheduled for this agent: loaded in
    launchd, its systemd timer enabled, or a line in the crontab."""
    from . import scheduler

    if backend == "launchd":
        return (
            scheduler.launchd_plist_path(agent_id, job).exists()
            and scheduler.launchd_job_active(agent_id, job)
        )
    if backend == "systemd":
        return (
            (scheduler.systemd_unit_dir() / scheduler.systemd_unit_names(agent_id, job)[1]).exists()
            and scheduler.systemd_timer_active(agent_id, job)
        )
    return scheduler.cron_has(crontab, agent_id, job.name)


def quiet_hours_on(agent_id: str) -> bool:
    """Whether the quiet hours are scheduled for this agent on this host."""
    from . import scheduler

    backend = scheduler.detect_backend()
    if backend == "unsupported":
        return False
    crontab = scheduler.read_crontab() if backend == "crontab" else ""
    return any(scheduled(agent_id, job, backend, crontab)
               for version in ["", *hour_versions(agent_id)] for job in scheduler.hour_jobs(version=version))


def upkeep_on(agent_id: str) -> bool:
    """Whether the upkeep between sessions is scheduled for this agent."""
    from . import scheduler

    backend = scheduler.detect_backend()
    if backend == "unsupported":
        return False
    crontab = scheduler.read_crontab() if backend == "crontab" else ""
    return any(scheduled(agent_id, job, backend, crontab) for job in scheduler.JOBS)
