"""The stdio proxy: client (agent app) <-> Guard <-> one upstream MCP server.

    client stdin  -> _pump_client -> peek -> request?  task: up.request() -> _write(reply)
                                          -> other?    up.notify(line)
    client stdout <- _write <- replies, plus server messages via Upstream.on_message

Every request gets its own task, so a slow call never blocks the ones behind it.
`_handle_request` is where the policy check and the rate limiter plug in next.

RULE: stdout is the protocol channel. Never print() anything; log to stderr only.
"""

from __future__ import annotations

import asyncio
import logging
import os
import stat
import sys
import threading

from .jsonrpc import (
    PARSE_ERROR,
    UPSTREAM_TIMEOUT,
    UPSTREAM_UNAVAILABLE,
    Envelope,
    error_reply,
    peek,
)
from .upstream import MAX_LINE, Upstream

log = logging.getLogger("mcpguard.proxy")


def _is_pipe(fd: int) -> bool:
    """asyncio's pipe transports only accept pipes, sockets and terminals, not files."""
    mode = os.fstat(fd).st_mode
    return stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode) or stat.S_ISCHR(mode)


async def _stdin_reader(loop: asyncio.AbstractEventLoop) -> asyncio.StreamReader:
    """Wrap stdin in an asyncio StreamReader.

    Normal case (agent apps use pipes): non-blocking reads on the event loop.
    Fallback (stdin redirected from a file): a thread reads and feeds the reader.
    """
    reader = asyncio.StreamReader(limit=MAX_LINE)
    fd = sys.stdin.fileno()
    if _is_pipe(fd) and sys.platform != "win32":
        await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
        return reader

    def feed() -> None:
        while chunk := os.read(fd, 65536):
            loop.call_soon_threadsafe(reader.feed_data, chunk)
        loop.call_soon_threadsafe(reader.feed_eof)

    threading.Thread(target=feed, name="stdin-reader", daemon=True).start()
    return reader


class _BlockingWriter:
    """Fallback for stdout redirected to a file: writes to a file never block for long."""

    def __init__(self) -> None:
        self._out = sys.stdout.buffer

    def write(self, data: bytes) -> None:
        self._out.write(data)

    async def drain(self) -> None:
        self._out.flush()


async def _stdout_writer(loop: asyncio.AbstractEventLoop) -> asyncio.StreamWriter | _BlockingWriter:
    """Wrap stdout in an asyncio StreamWriter (drain() gives backpressure)."""
    if not (_is_pipe(sys.stdout.fileno()) and sys.platform != "win32"):
        return _BlockingWriter()
    transport, protocol = await loop.connect_write_pipe(
        asyncio.streams.FlowControlMixin, sys.stdout
    )
    return asyncio.StreamWriter(transport, protocol, None, loop)


class Proxy:
    """Reads the client's messages and routes each one by its kind:

        request       -> its own task: up.request() -> write the reply (original id)
        notification  -> forwarded as-is (no reply expected)
        response      -> forwarded as-is (the client answering a server-initiated request)

    Messages the server starts (logs, progress, sampling) reach the client through
    Upstream's on_message callback, which is self._write.
    """

    def __init__(
        self,
        command: list[str],
        name: str,
        timeout: float,
        startup_timeout: float = 120.0,
        grace: float = 2.0,
    ):
        self.timeout = timeout
        # `initialize` is answered only once the server has started, which can take many
        # seconds (Python imports, `npx` downloading a package), so it gets its own limit.
        self.startup_timeout = startup_timeout
        self.grace = grace
        self.up = Upstream(name, command, on_message=self._write)
        self._out: asyncio.StreamWriter | _BlockingWriter | None = None
        self._write_lock = asyncio.Lock()
        # Keep a reference to every running task: asyncio only holds weak references,
        # so an unreferenced task can be garbage-collected mid-flight.
        self._inflight: set[asyncio.Task[None]] = set()

    async def _write(self, line: bytes) -> None:
        """Write one message to the client. Many tasks call this, so one at a time."""
        assert self._out is not None
        async with self._write_lock:
            try:
                self._out.write(line)
                await self._out.drain()
            except (ConnectionError, RuntimeError):
                log.debug("client stdout closed; dropping a message")

    async def _handle_request(self, env: Envelope) -> None:
        limit = self.startup_timeout if env.method == "initialize" else self.timeout
        try:
            reply = await self.up.request(env, timeout=limit)
        except TimeoutError:
            reply = error_reply(
                env.id, UPSTREAM_TIMEOUT, f"{self.up.name} did not answer within {limit:g}s"
            )
        except ConnectionError:
            reply = error_reply(env.id, UPSTREAM_UNAVAILABLE, f"{self.up.name} is not running")
        await self._write(reply)

    async def _pump_client(self, client_in: asyncio.StreamReader) -> None:
        debug = log.isEnabledFor(logging.DEBUG)
        while line := await client_in.readline():
            env = peek(line)
            if env is None:
                log.warning("client sent malformed JSON: %r", line[:200])
                await self._write(error_reply(None, PARSE_ERROR, "Parse error"))
                continue
            if debug:
                log.debug("-> %s %s id=%s", env.kind, env.method, env.id)

            if env.kind == "request":
                # A task per request: a slow call never blocks the ones behind it.
                task = asyncio.create_task(self._handle_request(env))
                self._inflight.add(task)
                task.add_done_callback(self._inflight.discard)
            else:
                await self.up.notify(line)
        log.info("client closed stdin")

    async def run(self) -> int:
        loop = asyncio.get_running_loop()
        client_in = await _stdin_reader(loop)
        self._out = await _stdout_writer(loop)
        await self.up.start()

        pump = asyncio.create_task(self._pump_client(client_in), name="client-pump")
        server_gone = asyncio.create_task(self.up.wait_closed(), name="server-watch")
        done, _ = await asyncio.wait({pump, server_gone}, return_when=asyncio.FIRST_COMPLETED)

        if pump in done:
            # Normal shutdown: the agent app went away. Let in-flight calls finish briefly,
            # then stop the server (any still waiting get "not running" errors).
            if self._inflight:
                await asyncio.wait(self._inflight, timeout=self.grace)
            await self.up.stop(self.grace)
        else:
            # The server died first: nothing left to proxy.
            log.error("%s stopped unexpectedly", self.up.name)
            pump.cancel()
            await self.up.stop(self.grace)
        if self._inflight:
            await asyncio.wait(self._inflight, timeout=self.grace)
        server_gone.cancel()

        if pump.done() and not pump.cancelled():
            exc = pump.exception()
            if exc and not isinstance(exc, ConnectionError):
                log.error("client pump failed: %r", exc)
                return 1

        assert self.up.proc is not None
        return self.up.proc.returncode or 0


async def run_proxy(command: list[str], name: str = "upstream", timeout: float = 60.0) -> int:
    return await Proxy(command, name, timeout).run()
