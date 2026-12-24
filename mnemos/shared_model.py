"""One copy of the meaning model for the whole machine.

Every session's server used to load the local model for itself. A new one took
about 490 MB, and its own work needs about 90: the rest was the same libraries
and the same model again. On one Mac, twenty-three open servers held 7.8 GB, and
the machine was short of memory.

So one small process holds the model, and the others ask it for their vectors:

- **A process that stays starts it** (a session's server, the person's page, a
  host's ``mnemos interface``: ``this_process_stays``), the first time it needs
  the model and nobody holds it. A command that runs for a moment uses the one
  that's there, and never starts one.
- **It runs as well as the best of them.** What a process starts inherits how
  the system ranks it (``_held_back``). One in the system's background never
  starts it: on a busy machine a copy there gets next to no processor, and
  could neither load nor make room for another. One held back less may (a quiet
  hour's server, what an agent that launchd keeps running starts, a terminal
  under ``nice``), and its copy gives way to the first session that isn't,
  which starts another.
- **One at a time.** Whoever starts it takes a lock first and hands it over, so
  sessions that open together start one between them, and the lock is free the
  moment the process is gone, however it went.
- **It is nobody's child** (``_AWAY``), so the session that happened to start
  it can be closed, with everything it started, and the others keep theirs.
- **It is asked over a unix socket** in ``~/.mnemos/run`` (the folder 0700, the
  socket 0600), named for the model and where its files are. It is given texts
  and answers with their vectors. It opens no store, keeps nothing, writes no
  log and never reaches the network.
- **It leaves by itself**, ``LINGER_SECONDS`` after the last process that used
  it has gone. Each keeps its connection for as long as it lives, and the
  system closes that whatever ends the process, so nobody has to say goodbye.
- **Slow is not broken.** While it loads, or on a machine too busy to answer,
  what is asked goes without its vector, as it does whenever embedding fails,
  and the next asking tries again. Loading a copy of one's own then is what a
  machine short of memory can least afford, and every session would at once.
  A command has no next asking, and there are never many at once: it loads its
  own.
- **Never less than before.** It changes who does the work, not what can be
  done: a process that couldn't load the model itself never asks. When the
  shared copy can't be started, can't load the model, can't be reached or keeps
  going away, the process loads its own, as it always did. When it goes away
  once, the next to need it starts another, and the text is asked again.

``MNEMOS_SHARED_MODEL=off`` has every process load its own. Where Python has no
unix sockets (Windows), each does.
"""

from __future__ import annotations

import errno
import faulthandler
import hashlib
import itertools
import json
import logging
import os
import queue
import socket
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # Windows, which has no unix sockets either
    fcntl = None  # type: ignore[assignment]

log = logging.getLogger(__name__)

# How the two ends talk, and how a text becomes its vector. A change to either
# raises it, and it is part of the socket's name: code that would disagree
# never meets.
PROTOCOL = 1
# "off": every process loads its own. Anything else, or nothing: they share.
SETTING = "MNEMOS_SHARED_MODEL"
OFF = "off"

# How long it stays with nobody using it: longer than an app takes to restart
# its sessions, so an update doesn't load the model again.
LINGER_SECONDS = 30.0
# How long opening an index waits to hear that it is ready, or can't be. A load
# that fails, fails soon; and a server that is starting has a client waiting.
MEET_SECONDS = 3.0
# How long the first asking waits for a copy that is starting or loading. It
# takes 1.5 to 7 s here, and several times that on a machine that has just
# started, with every app opening.
LOAD_SECONDS = 30.0
# And how long, in all, for one that is there and can't be reached: its socket
# opens in well under a second, before it loads anything.
REACH_SECONDS = 30.0
# How long one asking may take. It takes about 5 ms for a message and 60 for
# 32 passages, so past this the machine isn't answering anyone.
ANSWER_SECONDS = 10.0
# And the askings after one that ran out of time: a cycle that looks up fifty
# memories must not wait for each in turn.
SLOW_SECONDS = 1.0
# For how long. Then one is given the whole time again: where every answer
# takes two seconds, none given one would ever be in time.
SLOW_FOR_SECONDS = 20.0
# And each batch of a long list once its first was answered: nobody is waiting
# on it, and giving up would throw away what is done.
BATCH_SECONDS = 60.0
# An answer, or a load, that takes this long will never end. The process ends
# itself, and the next to need the model starts another.
STUCK_SECONDS = 120.0
HUNG_SECONDS = 600.0
# How often, while it is used, it looks whether its socket is still where
# others would find it: sooner than one of them gives up (``REACH_SECONDS``).
LOOK_SECONDS = 15.0
# Texts in one asking, the model's own batch: between two of them, someone
# else's message is answered.
TEXTS_AT_ONCE = 32
# Nothing said here comes near this: 32 of the longest captures.
MOST_BYTES = 64 * 1024 * 1024

# How far back macOS runs its background work (``_held_back``).
BACKGROUND = 27

LOADING = "loading"
READY = "ready"
FAILED = "failed"


class NotShared(Exception):
    """No shared copy will answer this process, and why: it loads its own."""


class NotReady(Exception):
    """The shared copy is there, or on its way, and didn't answer in time.
    What was asked goes without a vector; the next asking tries again."""


# Whether this process may start the shared copy.
_STAYS = False
# The first processes of the copies this one started (``_AWAY``), which end at
# once and are reaped the next time round.
_CHILDREN: list[subprocess.Popen] = []


def this_process_stays() -> None:
    """Say that this process stays (a session's server), so it may start the
    shared copy when it needs the model and nobody holds it."""
    global _STAYS
    _STAYS = True


def setting() -> str:
    """``MNEMOS_SHARED_MODEL``, as the environment has it."""
    from .simple_scope import named_in_the_environment

    return named_in_the_environment(SETTING).strip().lower()


def _held_back() -> int:
    """How far below the usual the system ranks this process, and so whatever
    it starts: 0 for a session someone opened. Never raises."""
    try:
        back = max(0, os.getpriority(os.PRIO_PROCESS, 0))
        if sys.platform == "darwin":
            # What launchd or a background job is held to isn't in that number:
            # the thread's own base priority says it (mach's THREAD_EXTENDED_INFO,
            # pth_priority), 31 as usual, 20 or 4 when held back.
            import ctypes

            libc = ctypes.CDLL(None)
            info, count = (ctypes.c_int32 * 28)(), ctypes.c_uint32(28)
            if libc.thread_info(libc.mach_thread_self(), 5, info, ctypes.byref(count)) == 0:
                back += max(0, 31 - info[10])
        return back
    except Exception:
        return 0


def paths(model_name: str, files: str) -> tuple[Path, Path] | None:
    """The socket and the lock of the shared copy of ``model_name`` whose files
    are in ``files``; None where there can be none (no unix sockets, or a home
    folder whose path is too long for one)."""
    from .cue import SOCKET_PATH_MAX, run_dir

    if fcntl is None or not hasattr(socket, "AF_UNIX"):
        return None
    named = "\0".join((str(PROTOCOL), model_name, os.path.realpath(os.path.expanduser(files or ""))))
    key = hashlib.sha256(named.encode("utf-8", "surrogateescape")).hexdigest()[:12]
    path = run_dir() / f"model-{key}.sock"
    if len(os.fsencode(str(path))) >= SOCKET_PATH_MAX:
        return None
    return path, path.with_suffix(".lock")


def join(model_name: str, files: str = "") -> SharedModel | None:
    """The machine's one copy of ``model_name``, or None when this process is
    to load its own: it is switched off, there can be none here, nobody holds
    one and this process isn't one to start it, or it couldn't be started or
    loaded (said in the log). A session joins one that isn't ready after
    ``MEET_SECONDS`` all the same, and its first asking waits for it. Never
    raises: a memory without the shared copy is a memory all the same."""
    try:
        if setting() == OFF:
            return None
        named = paths(model_name, files)
        if named is None:
            return None
        model = SharedModel(model_name, *named)
        try:
            model.wait(MEET_SECONDS)
        except NotReady as exc:
            if not _STAYS:
                raise NotShared(str(exc)) from None
        return model
    except NotShared as exc:
        # A command that found nobody is the ordinary case, not worth a word.
        level, why = logging.WARNING if _STAYS else logging.DEBUG, str(exc)
    except Exception as exc:
        level, why = logging.WARNING, f"{type(exc).__name__}: {exc}"
    log.log(level, "This process loads its own copy of the meaning model: %s", why)
    return None


def status(model_name: str, files: str = "") -> dict[str, Any] | None:
    """What the shared copy says of itself (``pid``, ``state``, how many are
    ``using`` it, how many seconds it has been ``up``), or None when there is
    none to ask. Starts nothing, and doesn't count as using it."""
    named = paths(model_name, files)
    try:
        sock = _connect(named[0]) if named is not None else None
        if sock is None:
            return None
        with sock:
            by = time.monotonic() + 2.0
            _send(sock, {"v": PROTOCOL, "op": "status"}, by=by)
            return _receive(sock, by=by)[0]
    except (NotShared, OSError, EOFError, ValueError):
        return None


def held(model_name: str, files: str = "") -> bool:
    """Whether some process holds the shared copy, or is starting it, whether
    or not it can be asked."""
    named = paths(model_name, files)
    try:
        return named is not None and _held(named[1])
    except NotShared:
        return False


# ── What the two ends say ──


def _send(sock: socket.socket, head: dict[str, Any], body: bytes = b"", *, by: float) -> None:
    """One message: the sizes of its two parts, a JSON object, and bytes."""
    said = json.dumps(head).encode("ascii")
    sock.settimeout(max(0.001, by - time.monotonic()))
    sock.sendall(struct.pack("!II", len(said), len(body)) + said + body)


def _receive(sock: socket.socket, *, by: float | None = None) -> tuple[dict[str, Any], bytes]:
    """The next message. Raises TimeoutError past ``by`` (never, without one),
    EOFError when the other end has gone, ValueError when it isn't ours."""
    said, body = struct.unpack("!II", _exactly(sock, 8, by))
    if said > MOST_BYTES or body > MOST_BYTES:
        raise ValueError("a message too long to be one")
    head = json.loads(_exactly(sock, said, by))
    if not isinstance(head, dict):
        raise ValueError("not a message")
    return head, _exactly(sock, body, by)


def _exactly(sock: socket.socket, size: int, by: float | None) -> bytes:
    got = bytearray()
    while len(got) < size:
        sock.settimeout(None if by is None else max(0.001, by - time.monotonic()))
        chunk = sock.recv(min(size - len(got), 1 << 20))
        if not chunk:
            raise EOFError("the other end has gone")
        got += chunk
    return bytes(got)


def _connect(path: Path) -> socket.socket | None:
    """A connection to whoever listens at ``path``, or None. Raises NotShared
    where this process isn't allowed one, as in a sandbox."""
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(1.0)
            sock.connect(str(path))
            return sock
        except OSError:
            sock.close()
            raise
    except PermissionError as exc:
        raise NotShared(f"it can't be reached from here: {type(exc).__name__}: {exc}") from exc
    except OSError:
        return None


# ── The end that asks ──


class SharedModel:
    """The machine's copy, as one process uses it, from any of its threads: one
    connection, one asking at a time. Raises ``NotReady`` when it doesn't
    answer in time, and ``NotShared`` when this process should load its own,
    then and from then on."""

    def __init__(self, model_name: str, path: Path, lock: Path) -> None:
        self.model_name = model_name
        self._path = path
        self._lock = lock
        self._sock: socket.socket | None = None
        self._turn = threading.Lock()
        # It has been ready for this process.
        self._ready = False
        # An asking ran out of time, and until then the next get only a moment.
        self._late_until = 0.0
        # Copies this process started, in a row, that weren't ready before they went.
        self._started = 0
        # Times in a row that it went away from an asking.
        self._lost = 0
        # Seconds spent on one that is there and can't be reached.
        self._unmet = 0.0
        # Why it is over for this process, once it is.
        self._over = ""

    def wait(self, seconds: float) -> None:
        """Until it is ready, for up to ``seconds``."""
        self._asking(None, seconds)

    def encode(self, sentences: str | list[str]) -> Any:
        """The vectors, each of length one, as Mnemos always asks for them: a
        row for each of ``sentences``, or the one vector of a single text,
        which is answered before anyone's batch."""
        import numpy as np

        if isinstance(sentences, str):
            return self._vectors([sentences], now=True)[0]
        # The batches the model would make itself, longest texts first, and in
        # its own way with those of one length: a text is padded to the longest
        # in its batch, and what else is in it can move a vector's last bit.
        order = np.argsort([-len(text) for text in sentences])
        rows: list[Any] = []
        for start in range(0, len(order), TEXTS_AT_ONCE):
            batch = [sentences[i] for i in order[start:start + TEXTS_AT_ONCE]]
            rows.append(self._vectors(batch, now=False, seconds=BATCH_SECONDS if rows else None))
        if not rows:
            return np.empty((0, 0), dtype=np.float32)
        found = np.concatenate(rows)
        vectors = np.empty_like(found)
        vectors[order] = found
        return vectors

    def _vectors(self, texts: list[str], *, now: bool, seconds: float | None = None) -> Any:
        import numpy as np

        head, body = self._asking({"op": "encode", "texts": texts, "now": now}, seconds or self._patience())
        if not head.get("ok"):
            raise RuntimeError(str(head.get("why") or "the shared meaning model gave no reason"))
        rows, dims = int(head.get("rows") or 0), int(head.get("dims") or 0)
        if rows != len(texts) or dims < 1 or len(body) != rows * dims * 4:
            raise RuntimeError("the shared meaning model answered something else")
        return np.frombuffer(body, dtype="<f4").reshape(rows, dims)

    def _patience(self) -> float:
        """How long the next asking may take."""
        if time.monotonic() < self._late_until:
            return SLOW_SECONDS
        return ANSWER_SECONDS if self._ready else LOAD_SECONDS

    def _asking(self, request: dict[str, Any] | None, seconds: float) -> tuple[dict[str, Any], bytes]:
        """Its answer to ``request`` within ``seconds``, or, without one, only
        that it is ready. When it goes away meanwhile, the one that takes its
        place is asked, once."""
        by = time.monotonic() + seconds
        if not self._turn.acquire(timeout=seconds):
            raise NotReady("the shared meaning model is still answering this process")
        try:
            if self._over:
                raise NotShared(self._over)
            for _ in range(2):
                sock = self._reach(by)
                if request is None:
                    return {}, b""
                late = False
                try:
                    _send(sock, {**request, "wait": by - time.monotonic()}, by=by)
                    answer = _receive(sock, by=by)
                    late = bool(answer[0].get("late"))
                    if not late:
                        self._late_until, self._lost = 0.0, 0
                        return answer
                except TimeoutError:
                    late = True
                except (OSError, EOFError, ValueError):
                    self._hang_up()
                    self._lost += 1
                if late:
                    raise NotReady("the shared meaning model did not answer in time")
                if self._lost >= 3:
                    raise NotShared("the shared one keeps going away")
            raise NotReady("the shared meaning model went away twice")
        except NotReady as exc:
            # Its answer may still come, and would be taken for the next one's.
            self._hang_up()
            if request is not None and not _STAYS:
                self._over = str(exc)
                raise NotShared(self._over) from None
            if request is not None and seconds > SLOW_SECONDS and time.monotonic() >= by:
                self._late_until = time.monotonic() + SLOW_FOR_SECONDS
            raise
        except NotShared as exc:
            self._hang_up()
            self._over = str(exc)
            raise
        finally:
            self._turn.release()

    def _hang_up(self) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            sock.close()

    def _reach(self, by: float) -> socket.socket:
        """The connection to the shared copy, its model loaded; one is started
        when nobody holds one and this process may."""
        if self._sock is not None:
            return self._sock
        looked = time.monotonic()
        while True:
            sock = _connect(self._path)
            if sock is not None:
                self._unmet = 0.0
                head = self._welcome(sock, by)
                if head.get("state") == READY:
                    self._started, self._ready, self._sock = 0, True, sock
                    return sock
                sock.close()
                if head and (self._started or head.get("from") == _place()[1]):
                    # It couldn't from the very place this process would load
                    # its own. From another, it says nothing about this one.
                    raise NotShared(str(head.get("why") or "the shared one could not load it"))
            now = time.monotonic()
            if not _held(self._lock):
                if not _STAYS:
                    raise NotShared("nobody holds one")
                if _held_back() >= BACKGROUND:
                    raise NotShared("nobody holds one, and one started here would run in the system's background")
                if self._started == 2:
                    raise NotShared("the shared one went away twice before it was ready")
                if self._start():
                    self._started += 1
                    self._unmet = 0.0
            elif sock is None:
                # Starting, or leaving; or its socket was cleared away.
                self._unmet += now - looked
                if self._unmet >= REACH_SECONDS:
                    raise NotShared("there is one, and it can't be reached from here")
            if now >= by:
                raise NotReady("the shared meaning model is still starting")
            looked = now
            _CHILDREN[:] = [child for child in _CHILDREN if child.poll() is None]
            time.sleep(0.05)

    def _welcome(self, sock: socket.socket, by: float) -> dict[str, Any]:
        """What it says of its model once that is settled: ready, or failed and
        why. Nothing ({}) when it went away first, as one does for a process
        that will start a better one (``_held_back``)."""
        joining: dict[str, Any] = {"v": PROTOCOL, "op": "join"}
        if _STAYS:
            joining["held_back"] = _held_back()
        why = "did not answer in time"
        try:
            # That it is loading, it says at once.
            soon = min(by, time.monotonic() + ANSWER_SECONDS)
            _send(sock, joining, by=soon)
            head, _ = _receive(sock, by=soon)
            while head.get("state") == LOADING:
                why = "is still loading"
                head, _ = _receive(sock, by=by)
            return head
        except TimeoutError:
            sock.close()
        except (OSError, EOFError, ValueError):
            return {}
        raise NotReady(f"the shared meaning model {why}")

    def _start(self) -> bool:
        """Start the process that holds the model. False when another process
        was first. The lock is taken here and handed over open, so there is no
        moment between when a second could start."""
        from .cue import ensure_run_dir

        if not sys.executable:
            raise NotShared("there is no Python here to start it with")
        where, place = _place()
        back = _held_back()
        if back:
            time.sleep(0.2)  # one the system ranks higher goes first, if one is starting it too
        try:
            folder = ensure_run_dir()
            fd = os.open(self._lock, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                if not _take(fd):
                    return False
                _CHILDREN.append(subprocess.Popen(
                    [sys.executable, "-c", _AWAY, _HOLDER, json.dumps(where), self.model_name,
                     str(self._path), str(fd), place, str(back)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    close_fds=True, pass_fds=(fd,), start_new_session=True, cwd=str(folder), env=_plain_env(),
                ))
                return True
            finally:
                os.close(fd)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise NotShared(f"it could not be started: {type(exc).__name__}: {exc}") from exc


def _place() -> tuple[list[str], str]:
    """Where a copy this process started would import from, and a short name
    for that with its Python: from the same place, a model that couldn't be
    loaded can't be.

    It is everything this process imports from, but the folder it runs in: a
    session's is some project's, and a torch.py there would break the model for
    every session, not only its own. Unless Mnemos itself is there."""
    here = {"", os.curdir}
    try:
        here |= {os.getcwd(), os.path.realpath(os.getcwd())}
    except OSError:
        pass  # deleted since, as a worktree is when its work is done
    where = [entry for entry in sys.path if entry not in here and os.path.isabs(entry)]
    mnemos = str(Path(__file__).resolve().parent.parent)
    if mnemos not in {os.path.realpath(entry) for entry in where}:
        where.insert(0, mnemos)
    return where, hashlib.sha256("\0".join([sys.executable, *where]).encode("utf-8", "surrogateescape")).hexdigest()[:12]


def _held(lock: Path) -> bool:
    """Whether someone holds the lock: there is a shared copy, or one on its
    way."""
    try:
        fd = os.open(lock, os.O_RDWR)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise NotShared(f"its lock can't be read: {type(exc).__name__}: {exc}") from exc
    try:
        return not _take(fd)
    finally:
        os.close(fd)


def _take(fd: int) -> bool:
    """Take the lock open at ``fd``, or say that someone has it."""
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as exc:
        if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
            return False
        raise NotShared(f"files can't be locked here: {type(exc).__name__}: {exc}") from exc


def _plain_env() -> dict[str, str]:
    """What the process that holds the model needs of this one's environment
    (where home and the model's files are), and nothing else: it serves every
    session, and carries no session's keys. The one it loads is its own."""
    from .simple_runtime import _PLAIN_ENV

    return {**{name: value for name, value in os.environ.items() if name.upper() in _PLAIN_ENV}, SETTING: OFF}


# ── The process that holds the model ──

# Started twice over: the first process starts the second and ends, so the one
# that stays is no session's child, and a session that is closed with all it
# started doesn't take everyone's model along. A fork that goes straight to an
# exec: on macOS, what torch loads can't be used in a process that only forked.
_AWAY = (
    "import os, sys\n"
    "if os.fork():\n"
    "    os._exit(0)\n"
    "os.execv(sys.executable, [sys.executable, '-c', *sys.argv[1:]])\n"
)
# It imports from where the process that started it does, and from nowhere
# else: ``python -c`` puts the folder it runs in first, so that goes before
# anything is imported but sys, which is built in. The first line is for
# whoever finds it in a list of processes.
_HOLDER = (
    "# Mnemos: the meaning model, one copy for every session here (mnemos/shared_model.py)\n"
    "import sys\n"
    "sys.path[:] = [entry for entry in sys.path if entry]\n"
    "import json\n"
    "sys.path[:] = json.loads(sys.argv[1])\n"
    "from mnemos.shared_model import hold\n"
    "hold(*sys.argv[2:])\n"
)


@contextmanager
def _ended_after(seconds: float) -> Iterator[None]:
    """Ends this process when what is inside isn't over in ``seconds``. The
    timer needs nothing of Python's, so it works on a call that never comes
    back."""
    faulthandler.dump_traceback_later(seconds, exit=True)
    try:
        yield
    finally:
        faulthandler.cancel_dump_traceback_later()


class _Asked:
    """Texts waiting for the model, and what became of them. Past ``by``,
    whoever asked has stopped waiting."""

    def __init__(self, texts: list[str], by: float) -> None:
        self.texts = texts
        self.by = by
        self.done = threading.Event()
        self.head: dict[str, Any] = {"ok": False, "late": True}
        self.body = b""


class _Holder:
    """The model, a thread for each process that uses it, and one that does the
    work: the main one, because every thread that asks torch for something
    keeps workers of its own for it."""

    def __init__(self, model_name: str, path: Path, place: str, held_back: int) -> None:
        self.model_name = model_name
        self.path = path
        # Of the process that started it: where it imports from, and how the
        # system ranks it.
        self.place = place
        self.held_back = held_back
        self._changed = threading.Condition()
        self._state = LOADING
        self._why = ""
        self._using = 0
        self._started = self._alone_since = time.monotonic()
        # A single text goes before a batch, and each in the order it came.
        self._asked: queue.PriorityQueue[tuple[int, int, _Asked | None]] = queue.PriorityQueue()
        self._count = itertools.count()
        self._listener: socket.socket | None = None
        self._inode: tuple[int, int] | None = None

    def run(self) -> int:
        """Hold the model until nobody uses it. Returns the exit status."""
        self._listen()
        threading.Thread(target=self._accept, name="mnemos-model-door", daemon=True).start()
        try:
            with _ended_after(HUNG_SECONDS):
                model = self._load()
        except Exception as exc:
            from .store.embedding_index import _describe_failure

            self._settle(FAILED, _describe_failure(exc))
            time.sleep(1.0)  # whoever is waiting hears why
            return 1
        self._settle(READY)
        looked = time.monotonic()
        while True:
            try:
                asked = self._asked.get(timeout=self._patience())[2]
            except queue.Empty:
                asked = None
            if asked is not None:
                # Whoever has stopped waiting is told so, and costs no work.
                well = time.monotonic() >= asked.by or self._answered(model, asked)
                asked.done.set()
                if not well:
                    time.sleep(1.0)  # whoever asked hears why
                    return 1
                if time.monotonic() - looked < LOOK_SECONDS:
                    continue
            looked = time.monotonic()
            if self._finished():
                return 0

    def _listen(self) -> None:
        # The lock is this process's: whatever is at the path, nobody is behind it.
        self.path.unlink(missing_ok=True)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(self.path))
        os.chmod(self.path, 0o600)
        listener.listen(128)
        made = os.stat(self.path)
        self._inode = (made.st_dev, made.st_ino)
        self._listener = listener

    def _load(self) -> Any:
        """The model, once it has read something: the first text takes longer."""
        from .store.embedding_index import _load_local_model

        model = _load_local_model(self.model_name)
        self._read(model, ["mnemos"])
        return model

    @staticmethod
    def _read(model: Any, texts: list[str]) -> Any:
        import numpy as np

        return np.asarray(model.encode(texts, normalize_embeddings=True, batch_size=TEXTS_AT_ONCE), dtype="<f4")

    def _answered(self, model: Any, asked: _Asked) -> bool:
        """Answer ``asked``. False when it is the model that can't, not only
        this text: its libraries changed under it, say. A process that went on
        would fail everyone for as long as any session stayed open."""
        try:
            with _ended_after(STUCK_SECONDS):
                rows = self._read(model, asked.texts)
            asked.head = {"ok": True, "rows": int(rows.shape[0]), "dims": int(rows.shape[1])}
            asked.body = rows.tobytes()
            return True
        except Exception as exc:
            from .store.embedding_index import _describe_failure

            asked.head = {"ok": False, "why": _describe_failure(exc)}
        try:
            with _ended_after(STUCK_SECONDS):
                self._read(model, ["mnemos"])
            return True
        except Exception:
            return False

    def _settle(self, state: str, why: str = "") -> None:
        with self._changed:
            self._state, self._why = state, why
            self._changed.notify_all()

    def _now(self) -> dict[str, Any]:
        with self._changed:
            return {
                "v": PROTOCOL, "state": self._state, "why": self._why, "from": self.place, "held_back": self.held_back,
                "pid": os.getpid(), "model": self.model_name, "using": self._using,
                "up": round(time.monotonic() - self._started, 1),
            }

    # When to go

    def _patience(self) -> float:
        """How long to wait for the next text."""
        with self._changed:
            if self._using:
                return LOOK_SECONDS
            return max(0.05, self._alone_since + LINGER_SECONDS - time.monotonic())

    def _finished(self) -> bool:
        with self._changed:
            if not self._using:
                return time.monotonic() - self._alone_since >= LINGER_SECONDS
        # Its socket was cleared away: nobody new can find it, and another
        # can't start. Those here move to that one when this one goes.
        return not self._still_there()

    def _still_there(self) -> bool:
        try:
            now = os.stat(self.path)
        except OSError:
            return False
        return (now.st_dev, now.st_ino) == self._inode

    def leave(self, code: int) -> None:
        """Go, and take the socket along if it is still this one's. Whoever was
        about to ask finds nobody there and starts another. Not the
        interpreter's own way out, which waits on torch."""
        try:
            if self._still_there():
                self.path.unlink(missing_ok=True)
        except OSError:
            pass
        os._exit(code)

    # Those who use it

    def _accept(self) -> None:
        listener = self._listener
        assert listener is not None
        try:
            while True:
                try:
                    conn, _ = listener.accept()
                    threading.Thread(target=self._talk, args=(conn,), name="mnemos-model-user", daemon=True).start()
                except (OSError, RuntimeError):
                    time.sleep(0.05)  # out of files or of threads, say: the next may be answered
        finally:
            self.leave(1)  # nobody could reach it any more

    def _talk(self, conn: socket.socket) -> None:
        """One process, from its first word until it goes."""
        joined = False
        try:
            head, _ = _receive(conn, by=time.monotonic() + ANSWER_SECONDS)
            if head.get("v") != PROTOCOL:
                return
            if head.get("op") == "status":
                _send(conn, self._now(), by=time.monotonic() + ANSWER_SECONDS)
                return
            if head.get("op") != "join":
                return
            back = head.get("held_back")
            if isinstance(back, int) and back < self.held_back:
                self.leave(0)  # it starts a quicker one, and everyone here moves to that
            with self._changed:
                self._using += 1
                joined = True
            said = self._now()
            _send(conn, said, by=time.monotonic() + ANSWER_SECONDS)
            if said["state"] == LOADING:
                with self._changed:
                    self._changed.wait_for(lambda: self._state != LOADING)
                said = self._now()
                _send(conn, said, by=time.monotonic() + ANSWER_SECONDS)
            while said["state"] == READY:
                # A session may ask nothing for days.
                head, _ = _receive(conn)
                texts, wait = head.get("texts"), head.get("wait")
                if (head.get("op") != "encode" or not isinstance(texts, list) or not 0 < len(texts) <= TEXTS_AT_ONCE
                        or not all(isinstance(text, str) for text in texts) or not isinstance(wait, (int, float))):
                    return
                asked = _Asked(texts, time.monotonic() + wait)
                self._asked.put((0 if head.get("now") else 1, next(self._count), asked))
                asked.done.wait()
                # One that stopped reading is let go rather than waited on.
                _send(conn, asked.head, asked.body, by=time.monotonic() + ANSWER_SECONDS)
        except (OSError, EOFError, ValueError):
            pass
        finally:
            conn.close()
            if joined:
                with self._changed:
                    self._using -= 1
                    self._alone_since = time.monotonic()
                self._asked.put((2, next(self._count), None))  # it may be time to start counting


def hold(model_name: str, path: str, lock: str, place: str, held_back: str) -> None:
    """The process that holds the model (``_HOLDER``), from its start to its
    end. ``lock`` is the open lock it was handed, its to keep while it lives."""
    os.set_inheritable(int(lock), False)
    holder = _Holder(model_name, Path(path), place, int(held_back))
    code = 1
    try:
        code = holder.run()
    finally:
        holder.leave(code)
