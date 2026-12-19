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
    done = _run(
        """
        import sys
        from mnemos.interface.openclaw_export import OpenClawExporter
        exporter = OpenClawExporter(None, sys.argv[1])
        exporter._export_memory_md = lambda agent_id: sys.argv[2]
        exporter._export_daily_log = lambda agent_id: ""
        exporter._export_beliefs = lambda agent_id: ""
        exporter._export_topics = lambda agent_id: {}
        exporter.export_all()
        """,
        str(tmp_path), NOTE,
    )

    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    written = (tmp_path / "MEMORY.md").read_bytes().decode("utf-8")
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
