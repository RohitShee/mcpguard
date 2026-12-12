"""The stdio proxy: client (agent app) <-> Guard <-> one upstream MCP server.

Two "pumps" run concurrently on one event loop:

    client stdin  --readline-->  [peek]  --send-->  upstream stdin
    client stdout <--write-----            <--readline--  upstream stdout

RULE: stdout is the protocol channel. Never print() anything; log to stderr only.
"""

from __future__ import annotations

import asyncio
import logging
import os
import stat
import sys
import threading

from .jsonrpc import peek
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


async def _pump_client_to_upstream(client: asyncio.StreamReader, up: Upstream) -> None:
    debug = log.isEnabledFor(logging.DEBUG)
    while line := await client.readline():
        if debug:
            env = peek(line)
            if env is None:
                log.debug("-> (malformed) %r", line[:200])
            else:
                log.debug("-> %s %s id=%s", env.kind, env.method, env.id)
        await up.send(line)
    log.info("client closed stdin")


async def _pump_upstream_to_client(
    up: Upstream, client: asyncio.StreamWriter | _BlockingWriter
) -> None:
    while line := await up.readline():
        client.write(line)
        await client.drain()
    log.info("%s closed stdout", up.name)


async def run_proxy(command: list[str], name: str = "upstream") -> int:
    loop = asyncio.get_running_loop()
    client_in = await _stdin_reader(loop)
    client_out = await _stdout_writer(loop)

    up = Upstream(name, command)
    await up.start()

    to_up = asyncio.create_task(_pump_client_to_upstream(client_in, up), name="client->up")
    to_client = asyncio.create_task(_pump_upstream_to_client(up, client_out), name="up->client")

    done, _ = await asyncio.wait({to_up, to_client}, return_when=asyncio.FIRST_COMPLETED)

    if to_up in done:
        # The agent app went away (normal shutdown). Close the server's stdin and keep
        # forwarding whatever it still writes until it exits.
        await up.stop()
        try:
            await asyncio.wait_for(to_client, timeout=2.0)
        except TimeoutError:
            to_client.cancel()
    else:
        # The server died or closed stdout first: nothing left to proxy.
        log.error("%s stopped unexpectedly", up.name)
        to_up.cancel()
        await up.stop()

    for task in (to_up, to_client):
        if task.done() and not task.cancelled() and (exc := task.exception()):
            log.error("%s failed: %r", task.get_name(), exc)
            return 1

    assert up.proc is not None
    return up.proc.returncode or 0
