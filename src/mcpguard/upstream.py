"""One upstream MCP server, run as a child process speaking JSON-RPC over stdio.
"""

from __future__ import annotations

import asyncio
import logging
import sys

log = logging.getLogger("mcpguard.upstream")

# StreamReader's default line limit is 64 KiB. MCP messages (e.g. a file's contents) can be
# far bigger, and readline() would raise. 16 MiB is a generous ceiling.
MAX_LINE = 16 * 1024 * 1024


class Upstream:
    def __init__(self, name: str, command: list[str]) -> None:
        self.name = name
        self.command = command
        self.proc: asyncio.subprocess.Process | None = None

    async def start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            *self.command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=sys.stderr,  # child logs flow into our stderr (Claude's log file)
            limit=MAX_LINE,
        )
        log.info("started %s (pid %s): %s", self.name, self.proc.pid, " ".join(self.command))

    async def send(self, line: bytes) -> None:
        """Write one newline-terminated message to the server."""
        assert self.proc and self.proc.stdin
        self.proc.stdin.write(line)
        await self.proc.stdin.drain()  # backpressure: wait if the pipe buffer is full

    async def readline(self) -> bytes:
        """Read one message from the server. b'' means the server closed its stdout."""
        assert self.proc and self.proc.stdout
        return await self.proc.stdout.readline()

    async def stop(self, grace: float = 2.0) -> None:
        """Close stdin (MCP's polite shutdown), then escalate: terminate, then kill."""
        if not self.proc or self.proc.returncode is not None:
            return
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
