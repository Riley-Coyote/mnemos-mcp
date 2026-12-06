"""Tests for the Hermes memory-provider integration."""

from __future__ import annotations

import importlib
import json
import os
import sqlite3
import sys
import types
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path
from threading import Event

import pytest

from mnemos.integrations.hermes import HermesMnemosConfig, MnemosMemoryProviderCore
from mnemos.integrations.hermes.installer import (
    build_diagnostics,
    install_hermes_plugin,
    provider_plugin_dirs,
    quickstart_hermes,
)


def _new_provider(tmp_path, *, agent_id="coder", person_id="riley", project_scope="mnemos"):
    return MnemosMemoryProviderCore(
        HermesMnemosConfig(
            db_path=str(tmp_path / "mnemos.db"),
            agent_id=agent_id,
            person_id=person_id,
            project_scope=project_scope,
            deep_maintenance=False,
        )
    )


def _install_yaml_stub(monkeypatch):
    yaml_stub = types.ModuleType("yaml")

    def safe_load(text):
        raw = str(text or "")
        try:
            return json.loads(raw)
        except Exception:
            pass
        for line in raw.splitlines():
            stripped = line.strip()
            if stripped.startswith("provider:"):
                return {"memory": {"provider": stripped.split(":", 1)[1].strip()}}
        if "description:" in raw:
            return {"description": "Local-first Mnemos identity-continuity provider for Hermes"}
        return {}

    yaml_stub.safe_load = safe_load
    yaml_stub.safe_dump = lambda data, **kwargs: json.dumps(data)
    monkeypatch.setitem(sys.modules, "yaml", yaml_stub)


def test_provider_imports_and_exposes_hermes_tools(tmp_path):
    provider = _new_provider(tmp_path)
    provider.initialize("session-1", hermes_home=tmp_path)

    try:
        schemas = provider.get_tool_schemas()
    finally:
        provider.shutdown()

    names = {schema["name"] for schema in schemas}
    assert {"mnemos_capture", "mnemos_recall", "mnemos_correct", "mnemos_handoff"} <= names


def test_provider_defaults_are_small_identity_continuity_defaults():
    config = HermesMnemosConfig()

    assert config.max_recall_results == 4
    assert config.max_context_chars == 2200
    assert config.max_wake_chars == 0  # the wake's own budget


def test_provider_context_stays_under_configured_budget(tmp_path):
    provider = MnemosMemoryProviderCore(
        HermesMnemosConfig(
            db_path=str(tmp_path / "mnemos.db"),
            agent_id="coder",
            person_id="riley",
            project_scope="mnemos",
            max_context_chars=800,
            max_wake_chars=800,
            max_recall_results=4,
        )
    )
    provider.initialize("session-1", hermes_home=tmp_path)

    try:
        for idx in range(8):
            provider.handle_tool_call(
                "mnemos_capture",
                {
                    "content": (
                        f"Riley identity-continuity preference {idx}: keep Hermes Mnemos "
                        "packets compact, scoped, local-first, and non-destructive. " * 4
                    ),
                    "importance": "high",
                },
            )
        prompt_block = provider.system_prompt_block()
        prefetched = provider.prefetch("identity-continuity preference compact scoped local-first")
    finally:
        provider.shutdown()

    assert len(prompt_block) <= 800
    assert len(prefetched) <= 800


def test_provider_can_capture_and_recall_in_temp_home(tmp_path):
    provider = _new_provider(tmp_path)
    provider.initialize("session-1", hermes_home=tmp_path)

    try:
        captured = json.loads(provider.handle_tool_call(
            "mnemos_capture",
            {
                "content": "Riley prefers Hermes Mnemos continuity to stay local-first.",
                "importance": "high",
            },
        ))
        recalled = json.loads(provider.handle_tool_call(
            "mnemos_recall",
            {"query": "local-first continuity", "max_results": 4},
        ))
    finally:
        provider.shutdown()

    assert captured["ok"] is True
    assert "Captured continuity" in captured["result"]
    assert recalled["ok"] is True
    assert "local-first" in recalled["result"]


def test_hermes_agent_scope_does_not_leak_between_agents(tmp_path):
    db_path = str(tmp_path / "shared.db")
    nova = MnemosMemoryProviderCore(
        HermesMnemosConfig(
            db_path=db_path,
            person_id="riley",
            project_scope="mnemos",
        )
    )
    vektor = MnemosMemoryProviderCore(
        HermesMnemosConfig(
            db_path=db_path,
            person_id="riley",
            project_scope="mnemos",
        )
    )
    nova.initialize("session-a", hermes_home=tmp_path, agent_identity="nova")
    vektor.initialize("session-b", hermes_home=tmp_path, agent_identity="vektor")

    try:
        nova.handle_tool_call(
            "mnemos_capture",
            {"content": "Nova remembers a scoped Hermes identity note.", "importance": "high"},
        )
        leaked = json.loads(vektor.handle_tool_call(
            "mnemos_recall",
            {"query": "scoped Hermes identity note"},
        ))
        found = json.loads(nova.handle_tool_call(
            "mnemos_recall",
            {"query": "scoped Hermes identity note"},
        ))
    finally:
        nova.shutdown()
        vektor.shutdown()

    assert "No relevant continuity found" in leaked["result"]
    assert "Nova remembers" in found["result"]


def test_hermes_scope_does_not_leak_between_people_or_projects(tmp_path):
    db_path = str(tmp_path / "shared.db")
    riley = MnemosMemoryProviderCore(
        HermesMnemosConfig(
            db_path=db_path,
            agent_id="coder",
            person_id="riley",
            project_scope="mnemos",
        )
    )
    alex = MnemosMemoryProviderCore(
        HermesMnemosConfig(
            db_path=db_path,
            agent_id="coder",
            person_id="alex",
            project_scope="mnemos",
        )
    )
    other_project = MnemosMemoryProviderCore(
        HermesMnemosConfig(
            db_path=db_path,
            agent_id="coder",
            person_id="riley",
            project_scope="other-project",
        )
    )
    riley.initialize("session-riley", hermes_home=tmp_path)
    alex.initialize("session-alex", hermes_home=tmp_path)
    other_project.initialize("session-other", hermes_home=tmp_path)

    try:
        riley.handle_tool_call(
            "mnemos_capture",
            {"content": "Riley's Mnemos Hermes scope contains a private identity note.", "importance": "high"},
        )
        person_leak = json.loads(alex.handle_tool_call(
            "mnemos_recall",
            {"query": "private identity note"},
        ))
        project_leak = json.loads(other_project.handle_tool_call(
            "mnemos_recall",
            {"query": "private identity note"},
        ))
        found = json.loads(riley.handle_tool_call(
            "mnemos_recall",
            {"query": "private identity note"},
        ))
    finally:
        riley.shutdown()
        alex.shutdown()
        other_project.shutdown()

    assert "Riley's Mnemos Hermes scope contains a private identity note" not in person_leak["result"]
    assert "Riley's Mnemos Hermes scope contains a private identity note" not in project_leak["result"]
    assert "private identity note" in found["result"]


def test_builtin_memory_files_are_never_overwritten(tmp_path):
    files = {
        "SOUL.md": "You are Hermes-Coder, a precise local-first engineering agent.",
        "MEMORY.md": "Hermes built-in long-term memory stays under Hermes control.",
        "USER.md": "Riley is the user profile managed by Hermes built-in memory.",
    }
    for name, content in files.items():
        (tmp_path / name).write_text(content, encoding="utf-8")

    provider = MnemosMemoryProviderCore(
        HermesMnemosConfig(
            db_path=str(tmp_path / "mnemos.db"),
            mirror_builtin_memory=True,
            deep_maintenance=False,
        )
    )
    provider.initialize("session-1", hermes_home=tmp_path, agent_identity="coder")

    try:
        provider.on_memory_write(
            "add",
            "user",
            "Riley wants Hermes built-in memory mirroring to remain non-destructive.",
            metadata={"source": "builtin"},
        )
    finally:
        provider.shutdown()

    for name, content in files.items():
        assert (tmp_path / name).read_text(encoding="utf-8") == content


def test_builtin_memory_write_is_mirrored_and_can_be_forgotten(tmp_path):
    provider = _new_provider(tmp_path)
    provider.initialize("session-1", hermes_home=tmp_path)

    try:
        provider.on_memory_write(
            "add",
            "user",
            "Riley wants identity-memory corrections to supersede stale claims.",
            metadata={"tool_name": "memory", "session_id": "session-1"},
        )
        before = provider.prefetch("identity-memory corrections")
        provider.on_memory_write("remove", "user", "identity-memory corrections", metadata={})
        after = json.loads(provider.handle_tool_call(
            "mnemos_recall",
            {"query": "identity-memory corrections"},
        ))
    finally:
        provider.shutdown()

    assert "supersede stale claims" in before
    assert "No relevant continuity found" in after["result"]


def test_provider_mode_activation_sets_mnemos_provider(tmp_path):
    result = install_hermes_plugin(hermes_home=tmp_path, mode="provider", activate=True)
    diagnostics = build_diagnostics(tmp_path)

    assert result.activated is True
    assert result.active_provider == "mnemos"
    assert diagnostics["mode"] == "provider"
    assert diagnostics["provider_mode_active"] is True
    assert diagnostics["active_memory_provider"] == "mnemos"
    for plugin_dir in provider_plugin_dirs(tmp_path):
        assert (plugin_dir / "__init__.py").exists()
        assert (plugin_dir / "plugin.yaml").exists()
    assert len(diagnostics["provider_shim_ready_dirs"]) == 2


def test_sidecar_mode_preserves_existing_external_provider_and_adds_mcp(tmp_path, monkeypatch):
    _install_yaml_stub(monkeypatch)
    (tmp_path / "config.yaml").write_text("memory:\n  provider: honcho\n", encoding="utf-8")

    result = install_hermes_plugin(
        hermes_home=tmp_path,
        mode="sidecar",
        activate=True,
        agent_id="coder",
        person_id="riley",
        project_scope="mnemos",
    )
    diagnostics = build_diagnostics(tmp_path)

    assert result.activated is False
    assert result.active_provider == "honcho"
    assert result.mcp_configured is True
    assert any("ignoring --activate" in warning for warning in result.warnings)
    assert diagnostics["mode"] == "sidecar"
    assert diagnostics["active_memory_provider"] == "honcho"
    assert diagnostics["mcp_server_configured"] is True
    assert diagnostics["mcp_server"]["args"] == [
        "serve",
        "--mode",
        "simple",
        "--agent-id",
        "coder",
        "--person-id",
        "riley",
        "--project-scope",
        "mnemos",
    ]
    assert not (tmp_path / "plugins" / "mnemos" / "__init__.py").exists()


# A Hermes checkout on this machine, if there is one: read when the module loads,
# before each test is given a home of its own (conftest.py).
LOCAL_HERMES = Path(os.environ.get("HERMES_CHECKOUT") or Path.home() / "Hermes")


def test_installed_shim_is_discoverable_by_local_hermes(tmp_path, monkeypatch):
    hermes_root = LOCAL_HERMES
    if not hermes_root.exists():
        pytest.skip("local Hermes checkout is not available")

    install_hermes_plugin(hermes_home=tmp_path, activate=True)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.syspath_prepend(str(hermes_root))
    if "yaml" not in sys.modules:
        yaml_stub = types.ModuleType("yaml")

        def safe_load(text):
            if "provider: mnemos" in str(text):
                return {"memory": {"provider": "mnemos"}}
            if "description:" in str(text):
                return {"description": "Local-first Mnemos identity continuity memory provider"}
            return {}

        yaml_stub.safe_load = safe_load
        yaml_stub.safe_dump = lambda data, **kwargs: json.dumps(data)
        monkeypatch.setitem(sys.modules, "yaml", yaml_stub)

    for name in list(sys.modules):
        if name == "plugins" or name.startswith("plugins.memory") or name.startswith("_hermes_user_memory"):
            sys.modules.pop(name, None)

    memory_plugins = importlib.import_module("plugins.memory")
    provider = memory_plugins.load_memory_provider("mnemos")

    assert provider is not None
    assert provider.name == "mnemos"
    assert provider.is_available() is True


def test_cli_hermes_sidecar_smoke_preserves_provider(tmp_path, capsys, monkeypatch):
    _install_yaml_stub(monkeypatch)
    from mnemos.cli import main

    (tmp_path / "config.yaml").write_text("memory:\n  provider: honcho\n", encoding="utf-8")

    code = main(["hermes", "install", "--hermes-home", str(tmp_path), "--mode", "sidecar"])
    out = capsys.readouterr().out
    doctor_code = main(["hermes", "doctor", "--hermes-home", str(tmp_path)])
    doctor = capsys.readouterr().out

    assert code == 0
    assert doctor_code == 0
    assert "Sidecar Mode" in out
    assert "memory.provider: honcho" in out
    assert "Mode:        Sidecar Mode" in doctor
    assert "Provider:    honcho" in doctor


def test_cli_hermes_provider_smoke_activates_provider(tmp_path, capsys, monkeypatch):
    _install_yaml_stub(monkeypatch)
    from mnemos.cli import main

    code = main([
        "hermes",
        "install",
        "--hermes-home",
        str(tmp_path),
        "--mode",
        "provider",
        "--activate",
    ])
    out = capsys.readouterr().out
    doctor_code = main(["hermes", "doctor", "--hermes-home", str(tmp_path)])
    doctor = capsys.readouterr().out

    assert code == 0
    assert doctor_code == 0
    assert "Provider Mode active: yes" in out
    assert "Mode:        Provider Mode" in doctor
    assert "Provider:    mnemos" in doctor


def test_quickstart_defaults_to_sidecar_with_existing_provider(tmp_path, monkeypatch):
    _install_yaml_stub(monkeypatch)
    (tmp_path / "config.yaml").write_text("memory:\n  provider: honcho\n", encoding="utf-8")

    result = quickstart_hermes(hermes_home=tmp_path)
    diagnostics = build_diagnostics(tmp_path)

    assert result.ok is True
    assert result.mode == "sidecar"
    assert result.preserved_provider == "honcho"
    assert diagnostics["active_memory_provider"] == "honcho"
    assert diagnostics["mcp_server_configured"] is True
    assert diagnostics["provider_shim_ready"] is False


def test_quickstart_agent_safe_never_changes_memory_provider(tmp_path, monkeypatch):
    _install_yaml_stub(monkeypatch)
    (tmp_path / "config.yaml").write_text("memory:\n  provider: supermemory\n", encoding="utf-8")

    result = quickstart_hermes(
        hermes_home=tmp_path,
        agent_safe=True,
        agent_id="coder",
        person_id="riley",
        project_scope="mnemos",
    )
    diagnostics = build_diagnostics(tmp_path)

    assert result.ok is True
    assert result.mode == "sidecar"
    assert diagnostics["active_memory_provider"] == "supermemory"
    assert diagnostics["mcp_server_configured"] is True
    assert diagnostics["mcp_server"]["args"] == [
        "serve",
        "--mode",
        "simple",
        "--agent-id",
        "coder",
        "--person-id",
        "riley",
        "--project-scope",
        "mnemos",
    ]
    assert "Preserved: SOUL.md, MEMORY.md, USER.md, AGENTS.md, and memory.provider" in result.summary()


def test_quickstart_provider_mode_requires_explicit_flag(tmp_path, monkeypatch):
    _install_yaml_stub(monkeypatch)

    default_result = quickstart_hermes(hermes_home=tmp_path)
    default_diagnostics = build_diagnostics(tmp_path)
    provider_result = quickstart_hermes(hermes_home=tmp_path, provider=True)
    provider_diagnostics = build_diagnostics(tmp_path)

    assert default_result.mode == "sidecar"
    assert default_diagnostics["active_memory_provider"] == ""
    assert default_diagnostics["mcp_server_configured"] is True
    assert provider_result.mode == "provider"
    assert provider_result.ok is True
    assert provider_diagnostics["active_memory_provider"] == "mnemos"
    assert provider_diagnostics["provider_mode_active"] is True


def test_quickstart_agent_safe_refuses_risky_mcp_replacement(tmp_path, monkeypatch):
    _install_yaml_stub(monkeypatch)
    existing = {
        "memory": {"provider": "honcho"},
        "mcp_servers": {"mnemos": {"command": "custom-mnemos", "args": ["serve"]}},
    }
    (tmp_path / "config.yaml").write_text(json.dumps(existing), encoding="utf-8")

    result = quickstart_hermes(hermes_home=tmp_path, agent_safe=True)
    config = json.loads((tmp_path / "config.yaml").read_text(encoding="utf-8"))

    assert result.ok is False
    assert config["memory"]["provider"] == "honcho"
    assert config["mcp_servers"]["mnemos"]["command"] == "custom-mnemos"
    assert any("agent-safe mode left it unchanged" in warning for warning in result.warnings)


def test_cli_hermes_quickstart_agent_safe_smoke(tmp_path, capsys, monkeypatch):
    _install_yaml_stub(monkeypatch)
    from mnemos.cli import main

    code = main(["hermes", "quickstart", "--hermes-home", str(tmp_path), "--agent-safe"])
    out = capsys.readouterr().out

    assert code == 0
    assert "Mnemos Hermes quickstart" in out
    assert "Mode: Sidecar Mode" in out
    assert "Agent-safe: yes" in out
    assert "Doctor summary:" in out
    assert "MCP sidecar: configured" in out
    assert "Restart: yes" in out


def test_cli_hermes_quickstart_provider_smoke(tmp_path, capsys, monkeypatch):
    _install_yaml_stub(monkeypatch)
    from mnemos.cli import main

    code = main(["hermes", "quickstart", "--hermes-home", str(tmp_path), "--provider"])
    out = capsys.readouterr().out

    assert code == 0
    assert "Mode: Provider Mode" in out
    assert "memory.provider: mnemos" in out
    assert "Provider shim: installed" in out


def test_docs_include_safe_hermes_agent_prompt():
    root = Path(__file__).resolve().parents[1]
    install_doc = (root / "HERMES_INSTALL.md").read_text(encoding="utf-8")
    integration_doc = (root / "docs" / "hermes-integration.md").read_text(encoding="utf-8")

    assert "Install Mnemos for yourself" in install_doc
    assert "quickstart --agent-safe" in install_doc
    assert "Do not overwrite SOUL.md, MEMORY.md, USER.md, AGENTS.md" in install_doc
    assert "memory.provider=mnemos" in install_doc or "provider: mnemos" in install_doc
    assert "Sidecar Mode is the default safe path" in install_doc
    assert "quickstart --agent-safe" in integration_doc


def test_durable_memories_do_not_leak_between_people_sharing_an_agent(tmp_path, monkeypatch):
    """Engrams carry only owner_agent_id; continuity is scoped by three.

    Two people talking to one agent each build their own continuity, but
    retrieval filtered engrams by agent alone — so one person's private
    durable memories surfaced in the other's recall while the continuity
    layer above them stayed correctly separated.

    The leak was masked: a templated `impact` was crowding the private
    memory out of the ranked results by accident. Removing the template is
    what made it visible.
    """
    home = tmp_path / "home"
    (home / ".mnemos").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    from mnemos.simple_runtime import MnemosRuntime

    db = str(tmp_path / "shared.db")
    secret = "Riley's private salary negotiation notes"

    riley = MnemosRuntime(db_path=db, agent_id="hermes", person_id="riley",
                          project_scope="work", use_dedicated_model=False)
    try:
        riley.capture(secret, importance="high")
        assert secret in riley.recall("salary negotiation notes"), (
            "the owner cannot see their own memory"
        )
    finally:
        riley.close()

    alex = MnemosRuntime(db_path=db, agent_id="hermes", person_id="alex",
                         project_scope="work", use_dedicated_model=False)
    try:
        assert secret not in alex.recall("private salary negotiation notes"), (
            "one person read another person's private memory"
        )
    finally:
        alex.close()

    other_project = MnemosRuntime(db_path=db, agent_id="hermes", person_id="riley",
                                  project_scope="personal", use_dedicated_model=False)
    try:
        assert secret not in other_project.recall("private salary negotiation notes"), (
            "a memory scoped to one project surfaced in another"
        )
    finally:
        other_project.close()


def test_prefetch_never_serves_what_was_forgotten_since(tmp_path):
    """prefetch cached by session and query, and nothing cleared it: after a
    forget, the same query in the same session returned the forgotten words."""
    provider = _new_provider(tmp_path)
    provider.initialize("session-1", hermes_home=tmp_path)
    try:
        provider.handle_tool_call("mnemos_capture",
                                  {"content": "The studio door code is ZEBRA4471."})
        assert "ZEBRA4471" in provider.prefetch("studio door code")
        provider.handle_tool_call("mnemos_correct",
                                  {"query": "studio door code ZEBRA4471", "action": "forget"})
        assert "ZEBRA4471" not in provider.prefetch("studio door code")
    finally:
        provider.shutdown()


def test_prefetch_sees_another_process_forget(tmp_path):
    from mnemos.simple_runtime import MnemosRuntime

    provider = _new_provider(tmp_path)
    provider.initialize("session-1", hermes_home=tmp_path)
    try:
        provider.handle_tool_call("mnemos_capture",
                                  {"content": "The studio door code is ZEBRA4471."})
        assert "ZEBRA4471" in provider.prefetch("studio door code")
        scope = provider.scope
        other = MnemosRuntime(db_path=str(tmp_path / "mnemos.db"), agent_id=scope.agent_id,
                              person_id=scope.person_id, project_scope=scope.project_scope)
        other.correct("", query="studio door code ZEBRA4471", action="forget")
        other.close()
        assert "ZEBRA4471" not in provider.prefetch("studio door code")
    finally:
        provider.shutdown()


def test_a_mirrored_replace_supersedes_what_it_replaced(tmp_path):
    """Hermes's replace names the old entry by a piece of its text
    (metadata old_text). It was captured beside the old one, both in use."""
    provider = _new_provider(tmp_path)
    provider.initialize("session-1", hermes_home=tmp_path)
    try:
        provider.on_memory_write("add", "memory", "The billing service deploys to Vercel.", metadata={})
        provider.on_memory_write("replace", "memory", "The billing service deploys to Fly.io.",
                                 metadata={"old_text": "billing service deploys to Vercel"})
        recalled = provider._runtime.recall("billing service deploys")
    finally:
        provider.shutdown()

    assert "Fly.io" in recalled
    assert "Vercel" not in recalled


def test_a_mirrored_replace_never_rewrites_an_unrelated_note(tmp_path):
    """With nothing mirrored that holds the old words, replace matched
    recall's closest note and rewrote the agent's own unrelated memory."""
    provider = _new_provider(tmp_path)
    provider.initialize("session-1", hermes_home=tmp_path)
    try:
        provider.handle_tool_call("mnemos_capture",
                                  {"content": "Calibrate the studio monitor before colour grading."})
        provider.on_memory_write("replace", "memory", "The studio monitor is a 27-inch panel.",
                                 metadata={"old_text": "studio monitor"})
        recalled = provider._runtime.recall("studio monitor")
    finally:
        provider.shutdown()

    assert "Calibrate the studio monitor" in recalled
    assert "27-inch" in recalled


def test_a_second_replace_finds_the_first(tmp_path):
    provider = _new_provider(tmp_path)
    provider.initialize("session-1", hermes_home=tmp_path)
    try:
        provider.on_memory_write("add", "memory", "The billing service deploys to Vercel.", metadata={})
        provider.on_memory_write("replace", "memory", "The billing service deploys to Fly.io.",
                                 metadata={"old_text": "deploys to Vercel"})
        provider.on_memory_write("replace", "memory", "The billing service deploys to Render.",
                                 metadata={"old_text": "deploys to Fly.io"})
        recalled = provider._runtime.recall("billing service deploys")
    finally:
        provider.shutdown()

    assert "Render" in recalled
    assert "Fly.io" not in recalled and "Vercel" not in recalled


def test_prefetch_still_caches_when_nothing_was_written(tmp_path, monkeypatch):
    from mnemos.simple_runtime import MnemosRuntime

    provider = _new_provider(tmp_path)
    provider.initialize("session-1", hermes_home=tmp_path)
    try:
        provider.handle_tool_call("mnemos_capture",
                                  {"content": "The studio door code is ZEBRA4471."})
        calls = []
        recall = MnemosRuntime._recall_own

        def count_recall(self, *args, **kwargs):
            calls.append(1)
            return recall(self, *args, **kwargs)

        monkeypatch.setattr(MnemosRuntime, "_recall_own", count_recall)
        first = provider.prefetch("studio door code")
        second = provider.prefetch("studio door code")
    finally:
        provider.shutdown()

    assert first == second and "ZEBRA4471" in first
    assert len(calls) == 1, "the second prefetch recalled again"


def test_sessions_reuse_store_and_index_but_keep_their_own_state(tmp_path):
    first = _new_provider(tmp_path)
    second = _new_provider(tmp_path)
    elsewhere = _new_provider(tmp_path / "profile-b")
    try:
        first.initialize("one", hermes_home=tmp_path, model="anthropic/claude-opus-5-5")
        first.system_prompt_block()
        first.handle_tool_call("mnemos_handoff", {"text": "One conversation is waiting for the tide."})
        runtime = first._runtime
        store, index = runtime._store, runtime._embedding_index
        first.shutdown()

        second.initialize("two", hermes_home=tmp_path, model="openai/gpt-5.5")
        elsewhere.initialize("three", hermes_home=tmp_path / "profile-b")
        assert second._runtime is not runtime
        assert second._runtime._store is store
        assert second._runtime._embedding_index is index
        assert second._runtime._store is not elsewhere._runtime._store
        assert runtime._session_id == 1
        assert second._runtime._session_id is None
        wake = second.system_prompt_block()
        assert "waiting for the tide" in wake and "A colleague's note is theirs" in wake
        assert second._runtime._session_id == 2
        assert second._runtime.author_model() == "openai/gpt-5.5"
        assert second._runtime.conversation != runtime.conversation
    finally:
        first.shutdown()
        second.shutdown()
        elsewhere.shutdown()


def test_timed_out_prefetch_does_not_block_introduce_or_wake(tmp_path, monkeypatch):
    from mnemos.integrations.hermes import provider as hermes
    from mnemos.simple_runtime import MnemosRuntime

    provider = _new_provider(tmp_path)
    provider.initialize("one", hermes_home=tmp_path)
    provider.handle_tool_call("mnemos_capture", {"content": "The kiln fires on Friday."})
    foreground_store = provider._runtime._store
    started, release = Event(), Event()
    recall_rows = MnemosRuntime._recall_rows

    def slow_search(runtime, *args, **kwargs):
        assert runtime._store is not foreground_store
        started.set()
        assert release.wait(10)
        return recall_rows(runtime, *args, **kwargs)

    monkeypatch.setattr(MnemosRuntime, "_recall_rows", slow_search)
    elapsed = 0.0
    monkeypatch.setattr(hermes, "time", types.SimpleNamespace(monotonic=lambda: elapsed))
    with ThreadPoolExecutor(max_workers=2) as pool:
        cue = pool.submit(provider.prefetch, "when does the kiln fire")
        try:
            assert started.wait(2)
            # As in Hermes, abandon the wait and leave the worker in flight.
            with pytest.raises(TimeoutError):
                cue.result(timeout=0.05)
            elapsed = hermes._PREFETCH_SECONDS + 0.1
            introduced = pool.submit(provider.handle_tool_call, "mnemos_introduce", {
                "agent_model": "anthropic/claude-opus-5-5",
            })
            assert "Introduction recorded" in introduced.result(timeout=1)
            assert "Mnemos Identity Continuity" in pool.submit(provider.system_prompt_block).result(timeout=1)
            assert not cue.done()
        finally:
            release.set()
        assert cue.result(timeout=2) == ""
    assert provider.recall_status() is None
    assert foreground_store._get_conn().execute(
        "SELECT COUNT(*) FROM memory_trace WHERE tool = 'cue'"
    ).fetchone()[0] == 0
    provider.shutdown()


def test_writable_opens_run_integrity_check_once_per_database(tmp_path, monkeypatch):
    from mnemos.store.sqlite_store import EngramStore

    checked = []
    real_check = EngramStore._run_integrity_check

    def integrity_check(conn: sqlite3.Connection):
        checked.append(Path(conn.execute("PRAGMA database_list").fetchone()[2]))
        real_check(conn)

    monkeypatch.setattr(EngramStore, "_run_integrity_check", staticmethod(integrity_check))
    path = tmp_path / "mnemos.db"
    for _ in range(2):
        EngramStore(path).close()
    another_path = tmp_path / "another.db"
    EngramStore(another_path).close()
    assert checked == [path, another_path]


def test_a_mirrored_replace_respects_its_target(tmp_path):
    """Two mirrored entries in different Hermes targets: the replace named the
    newest substring match, archiving the other target's entry."""
    provider = _new_provider(tmp_path)
    provider.initialize("session-1", hermes_home=tmp_path)
    try:
        provider.on_memory_write("add", "memory", "The image service deploys to Vercel.", metadata={})
        provider.on_memory_write("add", "user", "The billing service deploys to Vercel.", metadata={})
        provider.on_memory_write("replace", "memory", "The image service deploys to Fly.io.",
                                 metadata={"old_text": "deploys to Vercel"})
        recalled = provider._runtime.recall("service deploys")
    finally:
        provider.shutdown()

    assert "The billing service deploys to Vercel." in recalled
    assert "The image service deploys to Fly.io." in recalled
    assert "The image service deploys to Vercel." not in recalled


def test_an_ambiguous_replace_retires_nothing(tmp_path):
    provider = _new_provider(tmp_path)
    provider.initialize("session-1", hermes_home=tmp_path)
    try:
        provider.on_memory_write("add", "memory", "The image service deploys to Vercel.", metadata={})
        provider.on_memory_write("add", "memory", "The billing service deploys to Vercel.", metadata={})
        provider.on_memory_write("replace", "memory", "The image service deploys to Fly.io.",
                                 metadata={"old_text": "deploys to Vercel"})
        recalled = provider._runtime.recall("service deploys")
    finally:
        provider.shutdown()

    assert "The billing service deploys to Vercel." in recalled
    assert "The image service deploys to Vercel." in recalled
    assert "Fly.io" in recalled


def test_a_remove_with_no_content_is_mirrored(tmp_path):
    """Hermes sends a remove with empty content and the entry in metadata;
    it was dropped before the action was read."""
    provider = _new_provider(tmp_path)
    provider.initialize("session-1", hermes_home=tmp_path)
    try:
        provider.on_memory_write("add", "memory", "The vault code is QUARTZ8812.", metadata={})
        provider.on_memory_write("remove", "memory", "",
                                 metadata={"previous_content": "The vault code is QUARTZ8812."})
        recalled = provider._runtime.recall("vault code QUARTZ8812")
    finally:
        provider.shutdown()

    assert "QUARTZ8812" not in recalled
