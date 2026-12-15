"""Fake MCP server for tests and benchmarks: answers instantly with what it was given.

Because it does no real work, any latency measured through Guard is Guard's own overhead.
Run directly:  python tests/fakes/echo_server.py
"""
import asyncio
from mcp.server.mcpserver import MCPServer  # MCP Python SDK 2.x (was FastMCP in 1.x)

server = MCPServer("echo")


@server.tool()
def echo(text: str) -> str:
    """Return the text unchanged."""
    return text


@server.tool()
def blob(size: int) -> str:
    """Return a string of `size` bytes (to test large messages)."""
    return "x" * size

@server.tool()
async def slow(seconds: float) -> str:
    """Wait `seconds`, then answer (to test concurrency, timeouts and crashes)."""
    await asyncio.sleep(seconds)
    return "done"

if __name__ == "__main__":
    server.run()  # stdio transport by default
