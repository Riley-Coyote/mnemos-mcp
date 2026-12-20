"""Text files Mnemos reads and writes are UTF-8 whatever the locale says.

Each case runs in a child interpreter whose locale encoding is ASCII
(PYTHONUTF8=0, LC_ALL=C; on Windows the ANSI code page, cp1252, plays the
same part), because the encoding of a bare ``open()`` is fixed at startup.

The Arabic text is an agent's active-context note: the bytes of "ف" (D9 81)
include 0x81, which cp1252 cannot decode, so the bridge crashed on the first
sync of a Windows user writing in Arabic.
"""
import os
import subprocess
import sys
import textwrap

NOTE = "# السياق\nنعمل في مشروع الحج 🕋\n"


def _run(code: str, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONUTF8="0", PYTHONCOERCECLOCALE="0",
               LC_ALL="C", PYTHONIOENCODING="utf-8")
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code), *args],
        capture_output=True, env=env, timeout=60,
    )


def test_bridge_syncs_an_arabic_active_context(tmp_path):
    workspace = tmp_path / "ws"
    (workspace / "memory").mkdir(parents=True)
    (workspace / "memory" / "active-context.md").write_bytes(NOTE.encode("utf-8"))
    shared = tmp_path / "shared"

    done = _run(
        """
        import sys
        from mnemos.multiagent.bridge import CrossAgentBridge
        ws, shared = sys.argv[1:]
        bridge = CrossAgentBridge(agents_config=[{"name": "a", "workspace": ws}],
                                  shared_dir=shared)
        assert bridge.sync()["agents_synced"] == 1
        """,
        str(workspace), str(shared),
    )

    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    copied = (shared / "a-context.md").read_bytes().decode("utf-8")
    assert "نعمل في مشروع الحج 🕋" in copied


def test_openclaw_export_writes_arabic_memory_as_utf8(tmp_path):
    # The memory reaches the child in a file, not on its command line: under
    # LC_ALL=C, Linux decodes argv as ASCII and the Arabic would arrive as
    # surrogates before the exporter saw it (macOS always decodes argv as UTF-8).
    memory = tmp_path / "memory.txt"
    memory.write_bytes(NOTE.encode("utf-8"))
    out = tmp_path / "out"
    out.mkdir()
    done = _run(
        """
        import sys
        from pathlib import Path
        from mnemos.interface.openclaw_export import OpenClawExporter
        note = Path(sys.argv[2]).read_bytes().decode("utf-8")
        exporter = OpenClawExporter(None, sys.argv[1])
        exporter._export_memory_md = lambda agent_id: note
        exporter._export_daily_log = lambda agent_id: ""
        exporter._export_beliefs = lambda agent_id: ""
        exporter._export_topics = lambda agent_id: {}
        exporter.export_all()
        """,
        str(out), str(memory),
    )

    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    written = (out / "MEMORY.md").read_bytes().decode("utf-8")
    assert written.replace("\r\n", "\n") == NOTE


def test_agents_config_with_arabic_names_loads(tmp_path):
    config = tmp_path / "agents.json"
    config.write_bytes(
        '[{"name": "مساعد", "workspace": "/tmp/ws"}]'.encode("utf-8")
    )

    done = _run(
        """
        import json, sys
        from mnemos.multiagent.bridge import CrossAgentBridge
        bridge = CrossAgentBridge(agents_config=None, shared_dir=sys.argv[2],
                                  config_path=sys.argv[1])
        print(json.dumps(bridge._agents, ensure_ascii=False))
        """,
        str(config), str(tmp_path / "shared"),
    )

    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    assert "مساعد" in done.stdout.decode("utf-8")


def test_a_file_from_before_in_the_ansi_code_page_never_stops_a_sync(tmp_path):
    """Before this, Mnemos on Windows wrote the bridge's files in the ANSI code
    page, so one may hold "é" as the single byte E9, which isn't UTF-8. The
    shared copies are only compared, and are rewritten as UTF-8; an agent's
    own file that isn't UTF-8 skips that agent alone, and the others sync."""
    good, odd = tmp_path / "good", tmp_path / "odd"
    for workspace in (good, odd):
        (workspace / "memory").mkdir(parents=True)
    (good / "memory" / "active-context.md").write_bytes(NOTE.encode("utf-8"))
    (odd / "memory" / "active-context.md").write_bytes("café\n".encode("cp1252"))
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "good-context.md").write_bytes("café, before\n".encode("cp1252"))
    (shared / "cross-agent-context.md").write_bytes("café, before\n".encode("cp1252"))

    done = _run(
        """
        import json, sys
        from mnemos.multiagent.bridge import CrossAgentBridge
        good, odd, shared = sys.argv[1:]
        bridge = CrossAgentBridge(agents_config=[{"name": "good", "workspace": good},
                                                 {"name": "odd", "workspace": odd}],
                                  shared_dir=shared)
        result = bridge.sync()
        print(json.dumps([result["agents_synced"], result["agents_skipped"]]))
        """,
        str(good), str(odd), str(shared),
    )

    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    assert done.stdout.decode("utf-8").strip() == "[1, 1]"
    assert (shared / "good-context.md").read_bytes().decode("utf-8") == NOTE
    assert "نعمل في مشروع الحج" in (shared / "cross-agent-context.md").read_bytes().decode("utf-8")
