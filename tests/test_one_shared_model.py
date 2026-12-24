"""Sessions share one copy of the meaning model (``mnemos.shared_model``).

Every session's server loaded the model, and the libraries it needs, for
itself: a new one took about 490 MB, and its own work needs about 90.
Twenty-four open sessions held about 9 GB on a 36 GB machine.

Now one small process holds it and the others ask. These tests run that
process for real, with a stand-in for the model whose loading, speed and
failures they control, and real servers with the settings a person has: none.
"""

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
if not hasattr(socket, "AF_UNIX") or sys.platform == "win32":
    pytest.skip("no unix sockets here: each process loads its own copy", allow_module_level=True)

from mnemos import cue
from mnemos import shared_model as sm
from mnemos.store import embedding_index as ei

ROOT = Path(__file__).resolve().parent.parent
WAIT = 60  # for what takes a moment, on a machine that may be busy

# The libraries, as far as Mnemos uses them. Each process that imports or runs
# them says so in the log, and what they do is read from files beside them, so
# a test can change it while the process that holds the model runs.
_MODEL = '''
import hashlib, os, sys, time
from pathlib import Path
import numpy as np

KNOBS = Path(__file__).parent / "knobs"

def knob(name):
    try:
        return (KNOBS / name).read_text()
    except OSError:
        return ""

def note(line):
    with open(KNOBS / "log", "a") as out:
        out.write(f"{os.getpid()} {line}\\n")

note("import")
note("env " + " ".join(sorted(os.environ)))

def vector(text):
    row = np.frombuffer(hashlib.sha256(text.encode()).digest() * 12, dtype=np.uint8).astype("float32") + 1
    return row / np.linalg.norm(row)

class SentenceTransformer:
    def __init__(self, name, **options):
        note("load")
        time.sleep(float(knob("load_seconds") or 0))
        # Everywhere ("yes"), or in the processes that import from one folder.
        if knob("load_fails") and knob("load_fails") in ("yes", *sys.path):
            note("failed")
            raise OSError("the weights are torn")

    def encode(self, texts, normalize_embeddings=True, batch_size=32):
        rows = [texts] if isinstance(texts, str) else list(texts)
        note(f"encode {len(rows)} {rows[0][:20]}")
        if knob("dies_on") and any(knob("dies_on") in row for row in rows):
            os._exit(9)
        if knob("sick") or any("unreadable" in row for row in rows):
            raise RuntimeError("it can't read this")
        if any(knob("slow_on") in row for row in rows):
            time.sleep(float(knob("encode_seconds") or 0))
        found = np.stack([vector(row) for row in rows])
        return found[0] if isinstance(texts, str) else found
'''
_TORCH = '''
import os
from pathlib import Path

with open(Path(__file__).parent / "knobs" / "log", "a") as out:
    out.write(f"{os.getpid()} torch\\n")

def get_num_threads():
    return 2
'''


class Libraries:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.knobs = folder / "knobs"
        self.knobs.mkdir(parents=True)
        (folder / "sentence_transformers.py").write_text(_MODEL)
        (folder / "torch.py").write_text(_TORCH)
        (folder / "transformers.py").write_text("")

    def set(self, name: str, value: object) -> None:
        (self.knobs / name).write_text(str(value))

    def clear(self, name: str) -> None:
        (self.knobs / name).unlink(missing_ok=True)

    def said(self, what: str = "") -> list[tuple[int, str]]:
        """``(pid, line)`` for each line of the log that begins with ``what``."""
        try:
            lines = (self.knobs / "log").read_text().splitlines()
        except OSError:
            return []
        parted = [(int(pid), line) for pid, _, line in (row.partition(" ") for row in lines)]
        return [(pid, line) for pid, line in parted if line.startswith(what)]


@pytest.fixture
def home(tmp_path, monkeypatch):
    """HOME in the test's folder, by a path short enough for a unix socket."""
    real = tmp_path / "home"
    (real / ".mnemos").mkdir(parents=True)
    link = Path("/tmp") / f"mns-{uuid.uuid4().hex[:10]}"
    os.symlink(real, link)
    monkeypatch.setenv("HOME", str(link))
    yield link
    os.unlink(link)


@pytest.fixture
def libs(home, tmp_path, monkeypatch):
    """The stand-in libraries, first on the path, the model "downloaded", and
    sharing as it is by default. Every process that held the model goes with
    the test."""
    found = Libraries(tmp_path / "libs")
    monkeypatch.syspath_prepend(str(found.folder))
    monkeypatch.setenv("SENTENCE_TRANSFORMERS_HOME", str(found.folder))
    monkeypatch.delenv(sm.SETTING)
    yield found
    for pid in {pid for pid, _ in found.said()} - {os.getpid()}:
        command = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
        if "mnemos/shared_model.py" in command:
            os.kill(pid, signal.SIGKILL)


@pytest.fixture
def session(libs, monkeypatch):
    """This process as a session's server that hasn't needed the model yet,
    however the system ranks the suite."""
    monkeypatch.setattr(sm, "_held_back", lambda: 0)
    monkeypatch.setattr(sm, "_STAYS", True)
    forget(monkeypatch)
    return libs


def forget(monkeypatch) -> None:
    """This process, as if it had never asked for the model."""
    for name, value in {
        "_HAS_LOCAL": False, "_LOCAL_CHECKED": False, "_LOCAL_UNAVAILABLE": None, "_SHARED_MODELS": {},
        "_ENCODE_LOCKS": {}, "_OWN_COPY": False, "_LOGGED": set(),
    }.items():
        monkeypatch.setattr(ei, name, value)


def in_the_holder(monkeypatch, **changed: float) -> None:
    """The copies started from here on have these values of the module's."""
    line = "from mnemos.shared_model import hold\n"
    assert line in sm._HOLDER
    monkeypatch.setattr(sm, "_HOLDER", sm._HOLDER.replace(line, "".join(
        ["import mnemos.shared_model as sm\n", *(f"sm.{name} = {value}\n" for name, value in changed.items()), line],
    )))


def named() -> tuple[Path, Path]:
    found = sm.paths(ei.LOCAL_MODEL, ei._model_files())
    assert found is not None
    return found


def holder() -> dict | None:
    return sm.status(ei.LOCAL_MODEL, ei._model_files())


def own_way(text: str) -> list[float]:
    """The vector the stand-in model gives ``text``, wherever it runs."""
    import hashlib

    row = np.frombuffer(hashlib.sha256(text.encode()).digest() * 12, dtype=np.uint8).astype("float32") + 1
    return (row / np.linalg.norm(row)).tolist()


class Own:
    """A copy of the model this process loaded itself, and what it was asked."""

    def __init__(self, asked: list[str]) -> None:
        self.asked = asked

    def encode(self, text, normalize_embeddings=True):
        self.asked.append(text)
        return np.asarray(own_way(text))


def until(what, seconds: float = WAIT):
    by = time.monotonic() + seconds
    while time.monotonic() < by:
        found = what()
        if found:
            return found
        time.sleep(0.02)
    raise AssertionError("it never came")


def running() -> dict:
    """What the copy says of itself, once it answers: on a busy machine, one
    that was just started takes a moment to open its socket."""
    return until(holder)


def alive(pid: int) -> bool:
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


# ── Real processes ──

MNEMOS = "from mnemos.cli import main; raise SystemExit(main())"


def its_environment() -> dict[str, str]:
    """That of a real `mnemos`, which imports the stand-in libraries."""
    return {**os.environ, "PYTHONPATH": os.pathsep.join([os.environ["SENTENCE_TRANSFORMERS_HOME"], str(ROOT)])}


class Server:
    """A session's real server, spoken to as an MCP client does, with a
    process group of its own, as a session's is."""

    def __init__(self, db: Path, errors: Path) -> None:
        self.errors = errors
        self.process = subprocess.Popen(
            [sys.executable, "-c", MNEMOS, "serve", "--db-path", str(db), "--agent-id", "nova"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(errors, "w"), text=True,
            env=its_environment(), start_new_session=True,
        )
        self.asked = 0

    @property
    def pid(self) -> int:
        return self.process.pid

    def _say(self, message: dict) -> None:
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self.process.stdin.flush()

    def ask(self, method: str, **params) -> dict:
        self.asked += 1
        self._say({"id": self.asked, "method": method, "params": params})
        line = self.process.stdout.readline()
        assert line, self.errors.read_text()[-2000:]
        return json.loads(line)["result"]

    def greet(self) -> "Server":
        self.ask("initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "t", "version": "0"})
        self._say({"method": "notifications/initialized"})
        return self

    def call(self, tool: str, **arguments) -> str:
        said = self.ask("tools/call", name=tool, arguments=arguments)
        assert not said.get("isError"), said
        return "\n".join(part.get("text", "") for part in said["content"])

    def close(self) -> None:
        self.process.stdin.close()
        self.process.wait(timeout=WAIT)


@pytest.fixture
def servers(libs, tmp_path):
    started: list[Server] = []

    def start(count: int = 1) -> list[Server]:
        new = [Server(tmp_path / "memory.db", tmp_path / f"server-{len(started) + i}.txt") for i in range(count)]
        started.extend(new)
        return [server.greet() for server in new]

    yield start
    for server in started:
        server.process.kill()
        server.process.wait()


def test_sessions_that_open_together_share_one_copy(libs, servers, tmp_path):
    from mnemos.simple_runtime import MnemosRuntime

    runtime = MnemosRuntime(db_path=tmp_path / "memory.db", agent_id="nova", use_dedicated_model=False)
    runtime.close()
    cue.mark_hook_in_use()  # each server gets the model ready as it starts
    libs.set("load_seconds", 0.5)

    together = servers(4)
    for number, server in enumerate(together):
        server.call("mnemos_capture", content=f"Lamp number {number} is on the second shelf, by the door.")
    found = together[0].call("mnemos_recall", query="Lamp number 3 is on the second shelf, by the door.")

    assert "Lamp number 3" in found
    loads = [pid for pid, _ in libs.said("load")]
    assert len(loads) == 1, "one copy for all of them"
    assert loads[0] not in [server.pid for server in together], "in a process of its own"
    assert {pid for pid, _ in libs.said("torch")} == set(loads), "no session loads the libraries"
    until(lambda: (holder() or {}).get("using") == 4)
    # And what was stored is what the model makes of the words.
    import sqlite3

    with sqlite3.connect(tmp_path / "memory.db") as conn:
        stored = [np.frombuffer(row[0], dtype="float32").tolist() for row in conn.execute(
            "SELECT embedding FROM passage_vectors WHERE model_name = ?", (ei.LOCAL_MODEL,))]
    assert own_way("Lamp number 2 is on the second shelf, by the door.") in stored


@pytest.mark.parametrize("closed", ["by itself", "with everything it started"])
def test_the_session_that_started_it_can_be_closed(libs, servers, closed):
    first, = servers()
    first.call("mnemos_capture", content="The lamp is on the second shelf.")
    second, = servers()
    second.call("mnemos_capture", content="The keys are in the blue bowl.")
    there = until(holder)
    parent = int(subprocess.run(
        ["ps", "-o", "ppid=", "-p", str(there["pid"])], capture_output=True, text=True).stdout)
    assert parent != first.pid, "it is nobody's child"

    if closed == "by itself":
        first.close()
    else:
        os.killpg(first.pid, signal.SIGKILL)
        first.process.wait(timeout=WAIT)

    second.call("mnemos_capture", content="The ferry leaves at nine.")
    assert running()["pid"] == there["pid"], "the other keeps the same one"
    assert len(libs.said("load")) == 1


def test_a_server_whose_model_cannot_be_shared_works_as_before(libs, servers, monkeypatch):
    monkeypatch.setenv(sm.SETTING, "off")
    server, = servers()
    server.call("mnemos_capture", content="The lamp is on the second shelf.")
    assert [pid for pid, _ in libs.said("load")] == [server.pid]
    assert holder() is None


# ── What it answers ──


def test_the_vectors_are_the_models_own(session):
    index = ei.EmbeddingIndex()
    assert index.available
    texts = [f"passage {n} " * (1 + n * 7 % 40) for n in range(75)]

    assert index._embedder.embed("The lamp is on the shelf.") == own_way("The lamp is on the shelf.")
    assert index._embedder.batch_embed(texts) == [own_way(text) for text in texts], "each in its own place"
    assert index._embedder.batch_embed([]) == []
    asked = [int(line.split()[1]) for _, line in session.said("encode")]
    assert max(asked) <= sm.TEXTS_AT_ONCE


def test_a_message_is_answered_before_the_batches_that_wait(session):
    index = ei.EmbeddingIndex()
    index._embedder.embed("ready")
    session.set("encode_seconds", 0.3)
    others = [sm.SharedModel(ei.LOCAL_MODEL, *named()) for _ in range(6)]
    texts = [f"passage {n}" for n in range(sm.TEXTS_AT_ONCE * 2)]
    got: list[list[list[float]]] = []
    batches = [threading.Thread(target=lambda other=other: got.append(other.encode(texts).tolist())) for other in others]
    for batch in batches:
        batch.start()

    def answered() -> list[str]:
        return [line for _, line in session.said("encode") if "passage" in line or "message" in line]

    before = len(until(lambda: len(answered()) >= 2 and answered()))
    index._embedder.embed("a message")

    lines = answered()
    where = next(n for n, line in enumerate(lines) if "message" in line)
    assert where - before <= 2, "it waited for the batches that were there first"
    for batch in batches:
        batch.join(WAIT)
    assert got == [[own_way(text) for text in texts]] * 6


def test_one_process_can_ask_from_many_threads(session):
    index = ei.EmbeddingIndex()
    texts = [f"text {n}" for n in range(24)]
    got: dict[str, list[float]] = {}
    threads = [threading.Thread(target=lambda text=text: got.update({text: index._embedder.embed(text)}))
               for text in texts]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT)
    assert got == {text: own_way(text) for text in texts}, "no one is given another's answer"


def test_a_text_the_model_cannot_read_fails_alone(session):
    index = ei.EmbeddingIndex()
    pid = running()["pid"]
    assert index._embed("unreadable") is None
    assert "it can't read this" in index.status()["last_error"]
    assert index._embed("The lamp is on the shelf.") is not None
    assert running()["pid"] == pid
    assert index.available


# ── Who starts it, and who doesn't ──


def test_a_command_uses_the_one_that_is_there_and_never_starts_one(session, monkeypatch):
    monkeypatch.setattr(sm, "_STAYS", False)
    assert sm.join(ei.LOCAL_MODEL, ei._model_files()) is None
    assert not session.said() and not named()[1].exists(), "nothing was started, or left"

    monkeypatch.setattr(sm, "_STAYS", True)
    ei.EmbeddingIndex()
    monkeypatch.setattr(sm, "_STAYS", False)
    forget(monkeypatch)
    index = ei.EmbeddingIndex()
    assert index._embedder.embed("a question") == own_way("a question")
    assert os.getpid() not in [pid for pid, _ in session.said("load")]


def test_a_command_that_gets_no_answer_loads_its_own(libs, servers, tmp_path):
    """It has no next asking. While the shared copy didn't answer, `mnemos
    search` waited half a minute and then looked by words alone."""
    server, = servers()
    server.call("mnemos_capture", content="The lamp is on the second shelf.")
    stuck = until(holder)["pid"]
    os.kill(stuck, signal.SIGSTOP)

    done = subprocess.run(
        [sys.executable, "-c", "import mnemos.shared_model as sm; sm.MEET_SECONDS = sm.ANSWER_SECONDS = 0.3\n" + MNEMOS,
         "--db-path", str(tmp_path / "memory.db"), "--agent-id", "nova", "search", "The lamp is on the second shelf."],
        env=its_environment(), capture_output=True, text=True, timeout=WAIT)

    assert "The lamp is on the second shelf." in done.stdout, done.stderr[-2000:]
    others = {pid for pid, _ in libs.said("load")} - {stuck, server.pid}
    assert len(others) == 1, "the command's own"
    assert [pid for pid, line in libs.said("encode") if "The lamp" in line and pid in others]


def test_a_command_does_not_wait_out_a_long_load(session, monkeypatch):
    monkeypatch.setattr(sm, "MEET_SECONDS", 0.3)
    session.set("load_seconds", 600)
    sm.SharedModel(ei.LOCAL_MODEL, *named())._start()
    until(holder)
    own = []
    monkeypatch.setattr(ei, "_import_local", lambda: setattr(ei, "_HAS_LOCAL", True) or True)
    monkeypatch.setattr(ei, "_load_local_model", lambda name: Own(own))
    monkeypatch.setattr(sm, "_STAYS", False)
    began = time.monotonic()

    assert ei.EmbeddingIndex()._embed("a question") == own_way("a question")

    assert own == ["a question"] and time.monotonic() - began < sm.LOAD_SECONDS / 2


def test_a_command_whose_question_gets_no_answer_loads_its_own(session, monkeypatch):
    ei.EmbeddingIndex()._embedder.embed("ready")
    forget(monkeypatch)
    own = []
    monkeypatch.setattr(ei, "_load_local_model", lambda name: Own(own))
    monkeypatch.setattr(sm, "_STAYS", False)
    monkeypatch.setattr(sm, "ANSWER_SECONDS", 0.5)
    index = ei.EmbeddingIndex()
    session.set("encode_seconds", 30)

    assert index._embed("a question") == own_way("a question")

    assert own == ["a question"]


def test_one_the_system_holds_back_gives_way_to_a_session(session, monkeypatch):
    """What a process starts runs as the system ranks that process. A copy
    started by a quiet hour, or by an agent that launchd keeps running, would
    keep every session waiting behind other work, for as long as any was open."""
    monkeypatch.setattr(sm, "_held_back", lambda: 11)
    agent = sm.SharedModel(ei.LOCAL_MODEL, *named())
    assert agent.encode("ready").tolist() == own_way("ready")
    slow = running()
    assert slow["held_back"] == 11
    # Another that is held back as much has nothing better to offer.
    sm.SharedModel(ei.LOCAL_MODEL, *named()).wait(WAIT)
    assert running()["pid"] == slow["pid"]

    monkeypatch.setattr(sm, "_held_back", lambda: 0)
    index = ei.EmbeddingIndex()

    assert index._embed("a question") == own_way("a question")
    quick = running()
    assert quick["pid"] != slow["pid"] and quick["held_back"] == 0
    monkeypatch.setattr(sm, "_held_back", lambda: 11)
    assert agent.encode("again").tolist() == own_way("again")
    assert running()["pid"] == quick["pid"] and len(session.said("load")) == 2, "and the agent uses that one too"


def test_one_in_the_systems_background_never_starts_it(session, monkeypatch, caplog):
    """An hour an earlier Mnemos scheduled runs there. With the processor busy,
    a copy started from one took minutes to begin, and could not even make room
    for another."""
    monkeypatch.setattr(sm, "_held_back", lambda: sm.BACKGROUND)
    assert sm.join(ei.LOCAL_MODEL, ei._model_files()) is None
    assert not session.said() and "background" in caplog.text

    monkeypatch.setattr(sm, "_held_back", lambda: 0)
    assert sm.join(ei.LOCAL_MODEL, ei._model_files()).encode("ready").tolist() == own_way("ready")
    monkeypatch.setattr(sm, "_held_back", lambda: sm.BACKGROUND)
    assert sm.join(ei.LOCAL_MODEL, ei._model_files()).encode("ready").tolist() == own_way("ready"), "and it uses one"
    assert len(session.said("load")) == 1


def test_how_far_the_system_holds_a_process_back_is_known():
    def back(*under: str, first: str = "", then: str = "") -> int:
        script = (f"import os, runpy\nhow_far = runpy.run_path({sm.__file__!r})['_held_back']\n"
                  f"{first}\nsaid = how_far()\n{then}\nprint(said)")
        done = subprocess.run([*under, sys.executable, "-c", script], capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        return int(done.stdout)

    nice = os.getpriority(os.PRIO_PROCESS, 0)
    assert back("nice", "-n", "5") > back() or nice > 14
    if sys.platform == "darwin":
        # What launchd holds a job to, which no nice value shows. It goes to
        # the background only to be asked: starting or ending there can take
        # minutes.
        there, usual = "os.setpriority(4, 0, 0x1000)", "os.setpriority(4, 0, 0)"
        assert back(first=there, then=usual) == sm.BACKGROUND + nice
        assert back("taskpolicy", "-c", "utility") == 11 + nice


def test_a_process_that_could_not_load_the_model_never_asks(session, monkeypatch):
    asked = []
    monkeypatch.setattr(ei, "join_shared_copy", lambda *a: asked.append(a))
    monkeypatch.setattr(ei, "_import_local", lambda: False)
    monkeypatch.setattr(ei, "_model_on_this_machine", lambda name: False)
    assert not ei._check_local_deps()
    assert not asked, "a model that was never downloaded is said to be missing, not asked for"


@pytest.mark.parametrize("why", ["no unix sockets", "a home too long for one", "off"])
def test_where_it_cannot_be_shared_each_process_loads_its_own(session, monkeypatch, why):
    if why == "no unix sockets":
        monkeypatch.setattr(sm, "fcntl", None)
    elif why == "off":
        monkeypatch.setenv(sm.SETTING, "OFF ")
    else:
        monkeypatch.setenv("HOME", "/tmp/" + "h" * 90)
    assert sm.join(ei.LOCAL_MODEL, ei._model_files()) is None
    assert not session.said()


def test_the_check_up_loads_its_own_to_see_that_it_can(session, monkeypatch):
    ei.EmbeddingIndex()
    forget(monkeypatch)
    loaded = []
    monkeypatch.setattr(ei, "_import_local", lambda: loaded.append("import") or True)
    ei.load_it_here()
    ei._check_local_deps()
    assert loaded == ["import"]


def test_the_check_up_says_who_holds_it(session):
    from mnemos.cli import _shared_copy

    assert "none is running now" in _shared_copy()
    index = ei.EmbeddingIndex()
    index._embedder.embed("ready")
    assert _shared_copy() == (
        f"sessions share one copy of the model (process {running()['pid']}, in use by 1 now)"
    )
    named()[0].unlink()
    assert "one is running, and it can't be reached" in _shared_copy()


def test_it_is_private_and_carries_no_keys(session, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    monkeypatch.setenv("MNEMOS_PERSON_NAME", "Ada")
    ei.EmbeddingIndex()._embedder.embed("ready")
    (pid, line), = session.said("env")
    assert pid == running()["pid"]
    carried = set(line.split())
    assert not carried & {"ANTHROPIC_API_KEY", "MNEMOS_PERSON_NAME"}
    assert {"HOME", sm.SETTING} <= carried
    path, lock = named()
    assert [oct(p.stat().st_mode)[-3:] for p in (path.parent, path, lock)] == ["700", "600", "600"]


# ── When it goes, and what then ──


def test_it_leaves_once_nobody_uses_it(session, monkeypatch):
    in_the_holder(monkeypatch, LINGER_SECONDS=0.5)
    index = ei.EmbeddingIndex()
    index._embedder.embed("ready")
    pid = running()["pid"]
    time.sleep(1.5)
    assert alive(pid), "a session that asks nothing still keeps it"

    index._embedder._model._hang_up()  # as the system does when the session ends

    until(lambda: not alive(pid))
    path, lock = named()
    assert not path.exists()
    assert index._embedder.embed("again") == own_way("again"), "and the next to need it starts another"
    assert running()["pid"] != pid


def test_killed_while_in_use_it_is_replaced(session):
    index = ei.EmbeddingIndex()
    index._embedder.embed("ready")
    pid = running()["pid"]
    os.kill(pid, signal.SIGKILL)
    until(lambda: not alive(pid))

    assert index._embedder.embed("The lamp is on the shelf.") == own_way("The lamp is on the shelf.")

    assert running()["pid"] != pid
    assert os.getpid() not in [p for p, _ in session.said("load")], "no copy of its own for that"


def test_going_away_twice_is_not_being_slow(session, monkeypatch):
    """What takes its place has to load, which takes longer than an asking
    gets once one was late."""
    index = ei.EmbeddingIndex()
    index._embedder.embed("ready")
    monkeypatch.setattr(sm, "SLOW_SECONDS", 0.01)
    session.set("dies_on", "poison")
    with pytest.raises(sm.NotReady, match="went away twice"):
        index._embedder.embed("poison")
    assert index._embedder.embed("a question") == own_way("a question")


@pytest.mark.parametrize("busy", [False, True])
def test_a_socket_cleared_away_is_noticed(session, monkeypatch, busy):
    """However much it is asked: looking only when nobody did, it stayed where
    no new session could find it, and each of those loaded its own."""
    in_the_holder(monkeypatch, LOOK_SECONDS=0.5)
    index = ei.EmbeddingIndex()
    index._embedder.embed("ready")
    pid = running()["pid"]
    named()[0].unlink()

    def gone() -> bool:
        if busy:
            index._embedder.embed("a question")
        return not alive(pid)

    until(gone)
    assert index._embedder.embed("again") == own_way("again")
    assert running()["pid"] != pid


def test_many_at_once_start_one(session):
    found: list[sm.SharedModel | None] = []
    models = [sm.SharedModel(ei.LOCAL_MODEL, *named()) for _ in range(16)]
    session.set("load_seconds", 0.3)

    def ask(model):
        model.wait(WAIT)
        found.append(model.encode("together").tolist())

    threads = [threading.Thread(target=ask, args=(model,)) for model in models]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT)
    assert found == [own_way("together")] * 16
    assert len(session.said("load")) == 1


# ── Slow is not broken ──


def test_while_it_loads_what_is_asked_goes_without(session, monkeypatch):
    """On a machine that has just started, every session waits for the model at
    once. None may give up on it and load its own."""
    monkeypatch.setattr(sm, "MEET_SECONDS", 0.1)
    monkeypatch.setattr(sm, "LOAD_SECONDS", 0.5)
    monkeypatch.setattr(sm, "SLOW_SECONDS", 0.1)
    session.set("load_seconds", 4)

    index = ei.EmbeddingIndex()

    assert index.available, "meaning search is not off, only not ready"
    assert index._embed("too early") is None
    assert index.still_loading and index.available
    assert index.status()["last_error"].startswith("NotReady: the shared meaning model is still ")
    until(lambda: index._embed("The lamp is on the shelf."))
    assert not index.still_loading
    assert len(session.said("load")) == 1
    assert os.getpid() not in [pid for pid, _ in session.said("load")]


def test_opening_an_index_does_not_wait_out_a_long_load(session, monkeypatch):
    """A server in advanced mode opens one before it hears its client's first
    word, and the shared memory's upkeep opens one with that memory locked."""
    monkeypatch.setattr(sm, "MEET_SECONDS", 0.2)
    session.set("load_seconds", 5)

    index = ei.EmbeddingIndex()

    assert index.available and running()["state"] == sm.LOADING
    assert index._embed("The lamp") == own_way("The lamp"), "the first asking waits for it"


def test_an_answer_that_is_late_is_never_taken_for_the_next(session, monkeypatch):
    index = ei.EmbeddingIndex()
    index._embedder.embed("ready")
    pid = running()["pid"]
    monkeypatch.setattr(sm, "ANSWER_SECONDS", 0.3)
    monkeypatch.setattr(sm, "SLOW_SECONDS", 0.3)
    session.set("encode_seconds", 1)

    assert index._embed("the first") is None
    assert index.status()["last_error"] == "NotReady: the shared meaning model did not answer in time"
    session.clear("encode_seconds")

    assert until(lambda: index._embed("the second")) == own_way("the second")
    assert running()["pid"] == pid and len(session.said("load")) == 1


def test_after_one_late_answer_the_next_waits_only_a_moment(session, monkeypatch):
    index = ei.EmbeddingIndex()
    index._embedder.embed("ready")
    session.set("encode_seconds", 30)
    monkeypatch.setattr(sm, "ANSWER_SECONDS", 1.0)
    monkeypatch.setattr(sm, "SLOW_SECONDS", 0.05)
    assert index._embed("the first") is None
    began = time.monotonic()
    assert [index._embed(f"lookup {n}") for n in range(10)] == [None] * 10
    assert time.monotonic() - began < 5, "ten lookups did not each wait the whole time"


def test_on_a_slow_machine_one_late_answer_is_not_a_sessions_last(session, monkeypatch):
    """After it each asking got a second, until one was answered in that: where
    every answer takes longer, none ever was."""
    index = ei.EmbeddingIndex()
    index._embedder.embed("ready")
    monkeypatch.setattr(sm, "ANSWER_SECONDS", 2.0)
    monkeypatch.setattr(sm, "SLOW_SECONDS", 0.1)
    monkeypatch.setattr(sm, "SLOW_FOR_SECONDS", 1.0)
    session.set("encode_seconds", 4)
    assert index._embed("the first") is None
    session.set("encode_seconds", 0.4)

    assert until(lambda: index._embed("a question")) == own_way("a question")

    assert [index._embed(f"question {n}") for n in range(3)] == [own_way(f"question {n}") for n in range(3)]


def test_the_cue_waits_for_a_model_that_is_still_loading(session, monkeypatch, tmp_path):
    """The answerer stopped for good at the first try that failed, and every
    message of that session was then answered from words alone."""
    monkeypatch.setattr(sm, "MEET_SECONDS", 0.1)
    monkeypatch.setattr(sm, "LOAD_SECONDS", 0.3)
    monkeypatch.setattr(sm, "SLOW_SECONDS", 0.1)
    session.set("load_seconds", 3)
    answerer = cue.CueAnswerer(
        str(tmp_path / "none.db"), agent_id="nova", person_id="user", project_scope="global", claude_pid=4194304,
    )
    assert answerer._warm()
    assert answerer.warm.is_set()


def test_the_cue_gives_up_on_a_model_that_will_never_load(session, monkeypatch, tmp_path):
    session.set("load_fails", "yes")

    def torn(name):
        raise OSError("the weights are torn")

    monkeypatch.setattr(ei, "_import_local", lambda: setattr(ei, "_HAS_LOCAL", True) or True)
    monkeypatch.setattr(ei, "_load_local_model", torn)
    answerer = cue.CueAnswerer(
        str(tmp_path / "none.db"), agent_id="nova", person_id="user", project_scope="global", claude_pid=4194304,
    )
    done = []
    thread = threading.Thread(target=lambda: done.append(answerer._warm()), daemon=True)
    thread.start()
    thread.join(WAIT)
    assert done == [False], "it stops, and the session's messages are answered from words"


# ── Broken ──


def test_a_model_that_cannot_load_is_found_out_once_and_said(session, monkeypatch):
    session.set("load_fails", "yes")
    tried = []

    def load(name):
        tried.append(name)
        raise OSError("the weights are torn")

    monkeypatch.setattr(ei, "_import_local", lambda: True)
    monkeypatch.setattr(ei, "_load_local_model", load)
    monkeypatch.setattr(ei, "_HAS_LOCAL", False)

    assert sm.join(ei.LOCAL_MODEL, ei._model_files()) is None

    assert len(session.said("load")) == 1, "this process's own Python couldn't: no second try"
    index = ei._LocalEmbedder()
    with pytest.raises(OSError, match="torn"):
        index.embed("a question")
    assert tried == [ei.LOCAL_MODEL], "the process then tries for itself, and says why"


def test_a_failure_from_another_place_says_nothing_about_this_one(session, monkeypatch, tmp_path):
    """Two Mnemos on one machine can run on different Pythons, and a session
    can have a PYTHONPATH of its own: where one's libraries are broken, the
    other's may be fine."""
    elsewhere = str(tmp_path / "elsewhere")
    session.set("load_fails", elsewhere)
    session.set("load_seconds", 1)
    with monkeypatch.context() as patched:
        patched.syspath_prepend(elsewhere)
        assert sm.SharedModel(ei.LOCAL_MODEL, *named())._start()
    until(lambda: session.said("load"))
    ours = sm.SharedModel(ei.LOCAL_MODEL, *named())

    ours.wait(WAIT)

    assert ours.encode("a question").tolist() == own_way("a question")
    theirs, = [pid for pid, _ in session.said("failed")]
    assert [pid for pid, _ in session.said("load")] == [theirs, running()["pid"]]


def test_one_that_keeps_going_away_is_given_up(session, monkeypatch):
    """A text that ends the process holding the model would end it again for
    every session, each time its owner tried."""
    index = ei.EmbeddingIndex()
    session.set("dies_on", "poison")
    own = []
    monkeypatch.setattr(ei, "_load_local_model", lambda name: Own(own))
    for _ in range(4):
        found = index._embed("poison")
        if found:
            break
    assert own == ["poison"], "its owner goes on with a copy of its own"
    assert len(session.said("load")) <= 4
    # The others are left in peace.
    other = sm.SharedModel(ei.LOCAL_MODEL, *named())
    other.wait(WAIT)
    assert other.encode("The lamp").tolist() == own_way("The lamp")


def test_a_model_that_stops_working_is_replaced(session):
    """Its libraries were updated under it, say. A process that went on would
    fail every session for as long as any stayed open."""
    index = ei.EmbeddingIndex()
    index._embedder.embed("ready")
    pid = running()["pid"]
    session.set("sick", "yes")
    assert index._embed("The lamp is on the shelf.") is None
    until(lambda: not alive(pid))
    session.clear("sick")
    assert index._embed("The lamp is on the shelf.") == own_way("The lamp is on the shelf.")
    assert index.available


def test_an_answer_that_never_comes_ends_it(session, monkeypatch):
    in_the_holder(monkeypatch, STUCK_SECONDS=1)
    monkeypatch.setattr(sm, "ANSWER_SECONDS", 0.3)
    index = ei.EmbeddingIndex()
    pid = running()["pid"]
    session.set("encode_seconds", 600)
    assert index._embed("the first") is None
    until(lambda: not alive(pid))
    session.clear("encode_seconds")
    assert until(lambda: index._embed("the second")) == own_way("the second")


@pytest.mark.skipif(os.geteuid() == 0, reason="root may use any socket")
def test_a_process_that_may_not_use_the_socket_does_not_wait(session, monkeypatch):
    """A sandbox, say: it waited half a minute for a socket it is refused."""
    ei.EmbeddingIndex()._embedder.embed("ready")
    pid = running()["pid"]
    os.chmod(named()[0], 0)
    began = time.monotonic()

    assert sm.join(ei.LOCAL_MODEL, ei._model_files()) is None

    assert time.monotonic() - began < sm.MEET_SECONDS, "it was told at once"
    assert holder() is None and alive(pid), "and the check-up only says that it can't be reached"


def test_one_that_cannot_be_reached_is_not_waited_for_forever(session, monkeypatch):
    """The lock is held and nobody listens."""
    import fcntl

    monkeypatch.setattr(sm, "REACH_SECONDS", 0.5)
    path, lock = named()
    cue.ensure_run_dir()
    with open(lock, "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        model = sm.SharedModel(ei.LOCAL_MODEL, path, lock)
        with pytest.raises(sm.NotShared, match="can't be reached"):
            model.wait(WAIT)
    assert not session.said()


def test_a_project_with_a_torch_of_its_own_breaks_nobodys_model(session, monkeypatch, tmp_path):
    """The session that starts it runs in some project's folder, and Python
    looks there first when it is started with ``-m``."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "sentence_transformers.py").write_text("raise ImportError('the wrong one')")
    (project / "json.py").write_text("raise ImportError('the wrong one')")
    monkeypatch.chdir(project)
    for entry in (str(project), ""):
        monkeypatch.syspath_prepend(entry)
    where, _ = sm._place()
    assert str(project) not in where and "" not in where

    model = sm.join(ei.LOCAL_MODEL, ei._model_files())

    assert model is not None and model.encode("a question").tolist() == own_way("a question")


def test_a_session_whose_folder_was_deleted_still_starts_one(session, monkeypatch, tmp_path):
    """A worktree goes when its work is done, and its session can stay open."""
    gone = tmp_path / "worktree"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()
    with pytest.raises(OSError):
        os.getcwd()

    model = sm.join(ei.LOCAL_MODEL, ei._model_files())

    assert model is not None and model.encode("a question").tolist() == own_way("a question")


def test_a_copy_of_mnemos_run_from_its_own_folder_starts_itself(session, monkeypatch):
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(sys, "path", ["", *(entry for entry in sys.path if os.path.realpath(entry or ".") != str(ROOT))])
    assert sm._place()[0][0] == str(ROOT)


def test_a_long_list_is_not_lost_to_one_slow_moment(session, monkeypatch):
    """Cutting a store into passages again can be thousands of texts in one
    call: one batch that took too long threw away all that were done."""
    index = ei.EmbeddingIndex()
    index._embedder.embed("ready")
    monkeypatch.setattr(sm, "ANSWER_SECONDS", 1.0)
    session.set("encode_seconds", 2.5)
    session.set("slow_on", "last")  # the shortest, and so in the last batch
    texts = ["last", *(f"passage {n}" for n in range(sm.TEXTS_AT_ONCE * 2))]
    assert index._embedder.batch_embed(texts) == [own_way(text) for text in texts]


def test_a_start_that_fails_costs_nothing_but_the_sharing(session, monkeypatch):
    monkeypatch.setattr(sys, "executable", "/nowhere/python")
    assert sm.join(ei.LOCAL_MODEL, ei._model_files()) is None
    monkeypatch.setattr(sys, "executable", "/usr/bin/false")
    assert sm.join(ei.LOCAL_MODEL, ei._model_files()) is None
    assert not session.said()


def test_a_stranger_on_the_socket_is_let_go(session):
    index = ei.EmbeddingIndex()
    index._embedder.embed("ready")
    pid = running()["pid"]
    for said in (b"GET / HTTP/1.1\r\n\r\n", b"\xff" * 64, b"\x00\x00\x00\x02\x00\x00\x00\x00[]", b""):
        with socket.socket(socket.AF_UNIX) as sock:
            sock.connect(str(named()[0]))
            sock.sendall(said)
            sock.shutdown(socket.SHUT_WR)
            sock.settimeout(WAIT)
            try:
                assert sock.recv(100) == b""
            except ConnectionResetError:
                pass  # what Linux calls it, with some of what was said unread
    assert index._embedder.embed("again") == own_way("again")
    assert until(lambda: running()["using"] == 1) and running()["pid"] == pid
