# MCP Guard

An MCP server that wraps your other MCP servers. Drop it into any MCP client's config and every
tool call passes through Guard, which will add policy checks, rate limits and an audit log.

> **Status: Weekend 1, pass-through proxy.** Guard wraps one server and forwards every message
> untouched. Policy, multiple servers and rate limits land in the next weekends.

```
Agent app (Claude, Cursor)  <--stdio-->  MCP Guard  <--stdio-->  MCP server
```

## Quickstart (development)

```bash
uv sync                                     # install deps into .venv
uv run pytest                               # run the tests
uv run python bench/load.py                 # overhead: direct vs through Guard

# wrap any MCP server
uv run mcpguard run -- npx -y @modelcontextprotocol/server-everything
uv run mcpguard run --log-level debug -- uv run python tests/fakes/echo_server.py
```

## Use it from Claude Desktop

Settings → Developer → Edit Config, then add (use **absolute paths**: Claude Desktop does not
start in your project folder and may not have your shell's PATH):

```json
{
  "mcpServers": {
    "guarded-echo": {
      "command": "/absolute/path/to/uv",
      "args": [
        "run", "--directory", "/absolute/path/to/mcpguard",
        "mcpguard", "run", "--log-level", "debug", "--",
        "uv", "run", "python", "tests/fakes/echo_server.py"
      ]
    }
  }
}
```

Quit and reopen Claude Desktop. Guard's logs (stderr) appear in
`~/Library/Logs/Claude/mcp-server-guarded-echo.log` on macOS.

Claude Code: `claude mcp add --transport stdio guarded-echo -- uv run --directory /abs/path/mcpguard mcpguard run -- uv run python tests/fakes/echo_server.py`

## Layout

```
src/mcpguard/
  cli.py        typer entry point: `mcpguard run -- <server command>`
  proxy.py      the two pumps: client <-> Guard <-> upstream
  upstream.py   child process: start, send, readline, graceful stop
  jsonrpc.py    lazy envelope decode (msgspec.Raw keeps params unparsed)
tests/
  fakes/echo_server.py   instant-reply server for tests and benchmarks
  test_proxy.py          end-to-end through Guard with the official MCP client
bench/
  load.py       p50/p90/p99 direct vs through Guard
  BENCH.md      recorded results
```

## Performance

See [`bench/BENCH.md`](bench/BENCH.md). Target: under 2 ms p99 added latency.
