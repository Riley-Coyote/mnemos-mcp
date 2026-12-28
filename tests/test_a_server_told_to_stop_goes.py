"""A server that is told to stop goes, even with its pipe still open.

After it had answered one call, a SIGTERM no longer ended it: the exit waited
for the thread that reads the pipe, and that thread waited for the session's
next word. A server a session left behind was still there two and a half days
later, holding the model, and a second signal changed nothing. Told in the
middle of a save, it closed the store from inside SQLite: it crashed and lost
the save, or dropped the signal and stayed.
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SERVE = "from mnemos.cli import main; raise SystemExit(main())"
# The same, with a stop signal that lands on the commit of the next save once
# the file ``now`` is there.
STOPPED_IN_A_SAVE = """
import os, signal
from mnemos.store.sqlite_store import EngramStore
as_it_is = EngramStore._secure_sqlite_files
def told(store):
    as_it_is(store)
    if os.path.exists("now"):
        os.remove("now")
        os.kill(os.getpid(), signal.SIGTERM)
EngramStore._secure_sqlite_files = told
""" + SERVE
# The same, with one that lands as an advanced tool's save begins, which then
# takes a while.
STOPPED_AS_A_SAVE_BEGINS = """
import os, signal, time
import mnemos.mcp_server
from mnemos.store.sqlite_store import EngramStore
as_it_is = EngramStore.save_engram
def told(store, engram):
    if os.path.exists("now"):
        os.remove("now")
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(0.5)
    return as_it_is(store, engram)
EngramStore.save_engram = told
mnemos.mcp_server._setup_gate = lambda: None
""" + SERVE
# The same, with a stop signal the system gives to another thread than the main
# one, which is asleep. One that lands just as it goes to sleep is the same.
TOLD_ASLEEP = """
import signal, threading, time
threading.Thread(target=time.sleep, args=(999,), daemon=True).start()
signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGTERM])
""" + SERVE
# The same, with a save that never ends.
STUCK_IN_A_SAVE = """
import time
import mnemos.simple_mcp as simple
def capture(*args, **kwargs):
    open("now", "w").close()
    while True:
        time.sleep(1)
simple.STOP_SECONDS = 0.5
simple.MnemosRuntime.capture = capture
""" + SERVE


class Server:
    """A session's real server, its pipe held open."""

    def __init__(self, folder: Path, mode: str, script: str = SERVE) -> None:
        self.folder, self.said = folder, 0
        with open(folder / "errors.txt", "w") as errors:
            self.process = subprocess.Popen(
                [sys.executable, "-c", script, "serve", "--mode", mode, "--db-path", str(folder / "memory.db"),
                 "--agent-id", "nova"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, text=True, cwd=folder,
                env={**os.environ, "PYTHONPATH": str(ROOT)},
            )
        self.ask("initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "t", "version": "0"})
        assert self.answer(), (folder / "errors.txt").read_text()[-2000:]
        self.say(method="notifications/initialized")

    def say(self, **message) -> None:
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self.process.stdin.flush()

    def ask(self, method: str, **params) -> None:
        self.said += 1
        self.say(id=self.said, method=method, params=params)

    def answer(self) -> dict:
        line = self.process.stdout.readline()
        return json.loads(line) if line else {}

    def keep(self, words: str, tool: str = "mnemos_capture") -> None:
        self.ask("tools/call", name=tool, arguments={"content": words})

    def kept(self, words: str) -> list[int]:
        """How many memories and how many notes hold ``words``."""
        conn = sqlite3.connect(self.folder / "memory.db")
        try:
            return [conn.execute(f"SELECT COUNT(*) FROM {table} WHERE content = ?", (words,)).fetchone()[0]
                    for table in ("engrams", "hypomnema_entries")]
        finally:
            conn.close()

    def end(self) -> None:
        self.process.kill()
        self.process.wait()
        self.process.stdin.close()
        self.process.stdout.close()


@pytest.mark.parametrize("mode", ["simple", "advanced"])
def test_a_server_that_has_answered_goes_when_told(tmp_path, mode):
    server = Server(tmp_path, mode)
    try:
        server.keep("The lamp is on the second shelf.")
        assert "result" in server.answer()

        server.process.terminate()  # and the pipe stays open

        assert server.process.wait(timeout=30) == (1 if sys.platform == "win32" else 0)
        if sys.platform != "win32":
            assert not (tmp_path / "memory.db-wal").exists(), "it went without closing its store"
    finally:
        server.end()


@pytest.mark.skipif(sys.platform == "win32", reason="a stop signal ends a process at once there")
@pytest.mark.parametrize("mode", ["simple", "advanced"])
def test_a_server_told_while_asleep_wakes_and_goes(tmp_path, mode):
    """Seen once, on GitHub's Linux machine: told just as it went to sleep, it
    didn't wake, and stayed."""
    server = Server(tmp_path, mode, TOLD_ASLEEP)
    try:
        server.keep("The lamp is on the second shelf.")
        assert "result" in server.answer()
        time.sleep(1)  # what follows an answer is done, and it sleeps

        server.process.terminate()

        assert server.process.wait(timeout=30) == 0
        assert not (tmp_path / "memory.db-wal").exists(), "it went without closing its store"
    finally:
        server.end()


@pytest.mark.skipif(sys.platform == "win32", reason="a stop signal ends a process at once there")
@pytest.mark.parametrize("mode", ["simple", "advanced"])
def test_a_server_told_in_the_middle_of_a_save_finishes_it_and_goes(tmp_path, mode):
    server = Server(tmp_path, mode, STOPPED_IN_A_SAVE)
    try:
        server.keep("The first lamp is on the shelf.")
        assert "result" in server.answer()
        (tmp_path / "now").touch()

        server.keep("The second lamp is by the door.")

        assert server.process.wait(timeout=30) == 0
        assert not (tmp_path / "now").exists(), "the signal never landed"
        assert server.kept("The second lamp is by the door.") == [1, 1]
    finally:
        server.end()


@pytest.mark.skipif(sys.platform == "win32", reason="a stop signal ends a process at once there")
def test_a_save_that_takes_a_while_is_finished_too(tmp_path):
    """On mcp 2.x a call has a thread of its own, so the event loop was free
    to close the store under it. The save was lost, and the server said that
    it went well."""
    server = Server(tmp_path, "advanced", STOPPED_AS_A_SAVE_BEGINS)
    try:
        server.keep("The first lamp is on the shelf.", "mnemos_remember")
        assert "result" in server.answer()
        (tmp_path / "now").touch()

        server.keep("The second lamp is by the door.", "mnemos_remember")

        assert server.process.wait(timeout=30) == 0
        assert not (tmp_path / "now").exists(), "the signal never landed"
        assert server.kept("The second lamp is by the door.")[0] == 1
    finally:
        server.end()


@pytest.mark.skipif(sys.platform == "win32", reason="a stop signal ends a process at once there")
def test_a_server_stuck_in_a_call_is_ended_all_the_same(tmp_path):
    server = Server(tmp_path, "simple", STUCK_IN_A_SAVE)
    try:
        server.keep("The lamp is on the second shelf.")
        by = time.monotonic() + 30
        while not (tmp_path / "now").exists():
            assert time.monotonic() < by, "the call never began"
            time.sleep(0.02)

        server.process.terminate()

        assert server.process.wait(timeout=30) == 1, "and it doesn't say that it went well"
    finally:
        server.end()


@pytest.mark.parametrize("start", ["mnemos.simple_mcp:run_simple_server", "mnemos.mcp_server:run_server"])
def test_a_server_that_comes_back_leaves_its_process_alone(tmp_path, start):
    """Its pipe closed, and whoever ran it has more to do. The first draft of
    the fix ended the process two seconds later, whatever it was doing, and
    the next kept answering its signals."""
    module, run = start.split(":")
    script = (
        f"import signal, time, {module} as served, mnemos.simple_mcp as simple\n"
        "simple.STOP_SECONDS = 0.2\n"
        "getattr(served, 'mcp', simple.simple_mcp).run = lambda *a, **k: None\n"
        "simple.simple_mcp.run = lambda *a, **k: None\n"
        "signal.signal(signal.SIGINT, lambda *a: print('its own Ctrl-C'))\n"
        f"served.{run}(db_path={str(tmp_path / 'memory.db')!r}, agent_id='nova')\n"
        "signal.raise_signal(signal.SIGINT)\n"
        "time.sleep(1)\n"
        "print('still here')\n"
    )
    done = subprocess.run([sys.executable, "-c", script], env={**os.environ, "PYTHONPATH": str(ROOT)},
                          capture_output=True, text=True, timeout=60)
    assert done.stdout.split("\n")[:2] == ["its own Ctrl-C", "still here"], done.stderr[-2000:]


def test_a_test_run_that_is_ended_partway_does_not_pass(tmp_path):
    """That draft ended the suite's own process, and the run read as a pass
    (``pytest_configure`` in conftest.py)."""
    shutil.copy(ROOT / "tests/conftest.py", tmp_path / "conftest.py")
    (tmp_path / "test_two.py").write_text(
        "import os\ndef test_one():\n    os._exit(0)\ndef test_two():\n    pass\n")
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(tmp_path),
                           str(tmp_path)], cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(ROOT)},
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 1 and "ended partway, during test_two.py::test_one" in done.stderr, done
