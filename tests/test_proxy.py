"""End-to-end tests: the official MCP client talks to the echo server *through* Guard."""

import asyncio
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ECHO = str(Path(__file__).parent / "fakes" / "echo_server.py")
GUARD = [sys.executable, "-m", "mcpguard.cli", "run", "--"]


def guarded(*server_cmd: str) -> StdioServerParameters:
    cmd = [*GUARD, *server_cmd]
    return StdioServerParameters(command=cmd[0], args=cmd[1:])


async def test_list_and_call_through_guard():
    async with stdio_client(guarded(sys.executable, ECHO)) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert {t.name for t in tools.tools} == {"echo", "blob"}

            result = await session.call_tool("echo", {"text": "hello guard"})
            assert result.content[0].text == "hello guard"


async def test_message_bigger_than_asyncio_default_limit():
    # asyncio's default readline limit is 64 KiB; a 1 MB reply must still pass through.
    async with stdio_client(guarded(sys.executable, ECHO)) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("blob", {"size": 1_000_000})
            assert len(result.content[0].text) == 1_000_000


async def test_guard_exits_cleanly_when_client_disconnects():
    proc = await asyncio.create_subprocess_exec(
        *GUARD,
        sys.executable,
        ECHO,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    assert proc.stdin is not None
    proc.stdin.close()  # agent app goes away
    assert await asyncio.wait_for(proc.wait(), timeout=10) == 0


async def test_guard_reports_upstream_crash():
    proc = await asyncio.create_subprocess_exec(
        *GUARD,
        sys.executable,
        "-c",
        "import sys; sys.exit(3)",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    assert await asyncio.wait_for(proc.wait(), timeout=10) == 3
