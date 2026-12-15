"""One upstream MCP server, run as a child process speaking JSON-RPC over stdio.

The pattern ("pending futures"):

    request(env)                         _read_loop (one background task)
    ------------                         --------------------------------
    our_id = next counter                line = readline()
    pending[our_id] = Future()   <---    env = peek(line)
    send(with_id(env, our_id))           reply?  -> pending.pop(id).set_result(env)
    await the Future  (sleeps)           other?  -> on_message(line)  (proxy forwards it)
    return reply with caller's id        EOF?    -> fail every pending Future

Many callers can wait at once, each on its own Future; one reader delivers the replies.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import sys
from collections.abc import Awaitable, Callable

import msgspec

from .jsonrpc import Envelope, peek, with_id

log = logging.getLogger("mcpguard.upstream")

# StreamReader's default line limit is 64 KiB. MCP messages (e.g. a file's contents) can be
# far bigger, and readline() would raise. 16 MiB is a generous ceiling.
MAX_LINE = 16 * 1024 * 1024

# Called with every raw line from the server that is NOT a reply to request():
# notifications (logs, progress) and server-initiated requests (sampling, roots).
OnMessage = Callable[[bytes], Awaitable[None]]


class Upstream:
    def __init__(self, name: str, command: list[str], on_message: OnMessage) -> None:
        self.name = name
        self.command = command
        self.on_message = on_message
        self.proc: asyncio.subprocess.Process | None = None
        self._ids = itertools.count(1)  # Guard's own request ids: 1, 2, 3, ...
        self._pending: dict[int, asyncio.Future[Envelope]] = {}
        self._reader: asyncio.Task[None] | None = None
        self._closed = False

    # ---------- lifecycle ----------

    async def start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            *self.command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=sys.stderr,  # child logs flow into our stderr (Claude's log file)
            limit=MAX_LINE,
        )
        # Arguments can contain API keys, so log only the program name.
        log.info("started %s (pid %s): %s", self.name, self.proc.pid, self.command[0])
        self._reader = asyncio.create_task(self._read_loop(), name=f"{self.name}-reader")

    async def wait_closed(self) -> None:
        """Return once the server's stdout has closed (it exited or crashed)."""
        if self._reader:
            await asyncio.shield(self._reader)

    async def stop(self, grace: float = 2.0) -> None:
        """Close stdin (MCP's polite shutdown), then escalate: terminate, then kill."""
        if self.proc and self.proc.returncode is None:
            try:
                if self.proc.stdin and not self.proc.stdin.is_closing():
                    self.proc.stdin.close()
                await asyncio.wait_for(self.proc.wait(), grace)
            except TimeoutError:
                log.warning("%s did not exit, terminating", self.name)
                self.proc.terminate()
                try:
                    await asyncio.wait_for(self.proc.wait(), grace)
                except TimeoutError:
                    self.proc.kill()
                    await self.proc.wait()  # always reap, or the child becomes a zombie
            log.info("%s exited with code %s", self.name, self.proc.returncode)

        # The process is gone, so the reader hits EOF and ends by itself; cancel if not.
        if self._reader and not self._reader.done():
            try:
                await asyncio.wait_for(asyncio.shield(self._reader), grace)
            except TimeoutError:
                self._reader.cancel()

    # ---------- talking to the server ----------

    async def send(self, line: bytes) -> None:
        """Write one newline-terminated message to the server."""
        if self._closed or not (self.proc and self.proc.stdin):
            raise ConnectionError(f"{self.name} is not running")
        self.proc.stdin.write(line)
        await self.proc.stdin.drain()  # backpressure: wait if the pipe buffer is full

    async def notify(self, line: bytes) -> None:
        """Forward a notification (or a reply to a server request). Nothing comes back."""
        await self.send(line)

    async def request(self, env: Envelope, timeout: float = 60.0) -> bytes:
        """Send a request and return the server's reply, ready to write to the client.

        The reply carries the caller's ORIGINAL id: Guard's internal ids never leak out.
        Raises TimeoutError if no reply comes in time, ConnectionError if the server dies.
        """
        our_id = next(self._ids)
        future: asyncio.Future[Envelope] = asyncio.get_running_loop().create_future()
        self._pending[our_id] = future  # register BEFORE sending, so no reply can be missed
        try:
            await self.send(with_id(env, our_id))
            reply = await asyncio.wait_for(future, timeout)
        except TimeoutError:
            await self._cancel_on_server(our_id)
            raise
        finally:
            self._pending.pop(our_id, None)  # always clean up: success, timeout or crash
        return with_id(reply, env.id)

    async def _cancel_on_server(self, our_id: int) -> None:
        """Tell the server to stop working on a request we gave up on (MCP cancellation)."""
        msg = {
            "jsonrpc": "2.0",
            "method": "notifications/cancelled",
            "params": {"requestId": our_id, "reason": "timed out in MCP Guard"},
        }
        try:
            await self.send(msgspec.json.encode(msg) + b"\n")
        except ConnectionError:
            pass  # server already gone; nothing to cancel

    # ---------- the one and only reader of the server's stdout ----------

    async def _read_loop(self) -> None:
        assert self.proc and self.proc.stdout
        try:
            while line := await self.proc.stdout.readline():
                env = peek(line)
                if env is None:
                    # One bad line must not kill the reader (every caller would hang).
                    log.warning("%s sent malformed JSON: %r", self.name, line[:200])
                    continue
                if env.kind != "response":
                    await self.on_message(line)
                    continue
                future = self._pending.pop(env.id, None)  # type: ignore[arg-type]
                if future is None:
                    # Usually a reply that arrived after its caller timed out.
                    log.warning("%s sent a reply with unknown id %r", self.name, env.id)
                elif not future.done():
                    future.set_result(env)
        except Exception:
            log.exception("%s reader failed", self.name)
        finally:
            # Server is gone: wake every waiting caller with an error instead of a hang.
            self._closed = True
            error = ConnectionError(f"{self.name} closed its connection")
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(error)
            self._pending.clear()
            log.info("%s closed stdout", self.name)
