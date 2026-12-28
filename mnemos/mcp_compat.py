"""Where Mnemos meets the MCP SDK's server API, on mcp 1.x and on 2.x.

mcp 2.0 renamed FastMCP to MCPServer and moved it to ``mcp.server.mcpserver``;
the old import raises ``ModuleNotFoundError`` on 2.x. A server's version is a
constructor argument there, where 1.x took it on its private low-level server,
and there is no ``get_context()``: a tool that wants the request asks for it
with a ``Context`` parameter, which both versions fill in and leave out of the
tool's input schema. The handshake's client name is ``client_info`` on 2.x and
``clientInfo`` on 1.x.

Hermes pins mcp 2 in its own environment, which is where its plugin catalog
installs Mnemos; Claude Code, Codex and the rest start ``mnemos serve`` with
whatever mcp the install resolved. Everything else in Mnemos goes through
here, so neither version is a second-class door.
"""

from __future__ import annotations

import asyncio
import signal
import socket
import sys
import threading
from contextlib import contextmanager
from typing import Any
from collections.abc import Iterator, Mapping

try:  # mcp 2.x
    from mcp.server.mcpserver import Context, MCPServer as _SDKServer

    MCP_MAJOR = 2
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import Context, FastMCP as _SDKServer

    MCP_MAJOR = 1

__all__ = [
    "Context", "MCP_MAJOR", "Server", "client_name", "lowlevel_server", "make_server", "request_meta",
    "set_instructions", "wire",
]


class Server(_SDKServer):
    """The SDK's server, counting the calls it is working on
    (``calls_in_hand``). On 2.x each has a thread of its own, and nothing else
    says that one isn't finished yet (``simple_mcp.stop_when_told``)."""

    calls_in_hand = 0

    async def call_tool(self, *args: Any, **kwargs: Any) -> Any:
        self.calls_in_hand += 1
        try:
            return await super().call_tool(*args, **kwargs)
        finally:
            self.calls_in_hand -= 1

    async def run_stdio_async(self) -> None:
        with _woken_by_signals():
            await super().run_stdio_async()


@contextmanager
def _woken_by_signals() -> Iterator[None]:
    """While what is inside runs, a signal wakes the event loop.

    Python runs a signal's handler once the main thread is next at work. One
    that lands just as the loop goes to sleep, or that the system gives to
    another thread, doesn't wake it, and a server told to stop then stayed, as
    asleep as before, until its session's next word. So the signal writes to a
    socket the loop listens on. On Windows a stop signal ends a process at once,
    and a server run off the main thread has no signals to hear."""
    if sys.platform == "win32" or threading.current_thread() is not threading.main_thread():
        yield
        return
    loop = asyncio.get_running_loop()
    heard, told = socket.socketpair()
    heard.setblocking(False)
    told.setblocking(False)
    before = signal.set_wakeup_fd(told.fileno(), warn_on_full_buffer=False)
    loop.add_reader(heard, heard.recv, 4096)
    try:
        yield
    finally:
        signal.set_wakeup_fd(before)
        loop.remove_reader(heard)
        heard.close()
        told.close()


def make_server(name: str, *, instructions: str, version: str) -> Server:
    """A server that tells clients its name, instructions and version."""

    if MCP_MAJOR >= 2:
        return Server(name, instructions=instructions, version=version)
    server = Server(name, instructions=instructions)
    server._mcp_server.version = version
    return server


def lowlevel_server(server: Server) -> Any:
    """The SDK's low-level server under a high-level one."""

    return server._lowlevel_server if MCP_MAJOR >= 2 else server._mcp_server


def set_instructions(server: Server, instructions: str) -> None:
    """What the server tells a client when it connects, from now on. The SDK
    takes them only when a server is made, before Mnemos knows its memory."""

    lowlevel_server(server).instructions = instructions


def wire(model: Any) -> dict[str, Any]:
    """An SDK model (a tool, a result) as it goes over the wire, keyed
    ``inputSchema``, ``isError``, ``structuredContent``. 1.x names its
    attributes that way and 2.x in snake_case, but both send these."""

    return model.model_dump(by_alias=True)


def client_name(ctx: Context | None) -> str:
    """The name the MCP client gave in its handshake, or "" when there's no
    request (a direct call) or it can't be read. Never raises."""

    try:
        params = ctx.session.client_params
        info = getattr(params, "client_info", None) or getattr(params, "clientInfo", None)
        return str(getattr(info, "name", "") or "").strip()
    except Exception:
        return ""


def request_meta(ctx: Context | None) -> dict[str, Any]:
    """The inbound _meta map: a model on SDK 1, a mapping on SDK 2."""
    try:
        meta = ctx.request_context.meta
        if isinstance(meta, Mapping):
            return dict(meta)
        return meta.model_dump(by_alias=True) if meta is not None else {}
    except (AttributeError, ValueError):
        return {}
