"""Upstream on its own (no proxy): request/reply, concurrency, timeouts, crashes."""

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest

from mcpguard.jsonrpc import peek
from mcpguard.upstream import Upstream

ECHO = str(Path(__file__).parent / "fakes" / "echo_server.py")
INITIALIZE = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "test", "version": "0"},
}


def req(msg_id, method, params=None):
    """Build a request Envelope the way the proxy would get it from the client."""
    msg = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        msg["params"] = params
    return peek(json.dumps(msg).encode() + b"\n")


def call(msg_id, tool, **arguments):
    return req(msg_id, "tools/call", {"name": tool, "arguments": arguments})


def text_of(reply: bytes) -> str:
    return json.loads(reply)["result"]["content"][0]["text"]


async def _noop(line: bytes) -> None:
    pass


@pytest.fixture
async def up():
    """A started echo server that has completed the MCP handshake."""
    server = Upstream("echo", [sys.executable, ECHO], on_message=_noop)
    await server.start()
    await server.request(req("init", "initialize", INITIALIZE), timeout=15)
    await server.notify(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
    yield server
    await server.stop()


# ---------- Step 1: request -> reply ----------


async def test_reply_carries_the_callers_original_id(up):
    reply = await up.request(call("client-7", "echo", text="hello"))
    assert json.loads(reply)["id"] == "client-7"  # Guard's internal id never leaks
    assert text_of(reply) == "hello"
    assert reply.endswith(b"\n")


async def test_same_client_id_twice_is_fine(up):
    # Two clients (later: two servers) may reuse id 1. Guard's own ids keep them apart.
    a, b = await asyncio.gather(
        up.request(call(1, "echo", text="first")),
        up.request(call(1, "echo", text="second")),
    )
    assert {text_of(a), text_of(b)} == {"first", "second"}


# ---------- Step 2: concurrency ----------


async def test_slow_call_does_not_block_fast_ones(up):
    finished: list[str] = []

    async def run(label, env):
        await up.request(env)
        finished.append(label)

    t0 = time.perf_counter()
    await asyncio.gather(
        run("slow", call(100, "slow", seconds=1)),
        *(run(f"echo{i}", call(i, "echo", text=str(i))) for i in range(5)),
    )
    elapsed = time.perf_counter() - t0

    assert elapsed < 1.8  # in parallel: about 1 s, not 1 s + 5 echoes in a row
    assert finished[-1] == "slow"  # every echo came back before the slow call


# ---------- Step 3: no leaks + timeout ----------


async def test_no_pending_entries_left_after_calls(up):
    await asyncio.gather(*(up.request(call(i, "echo", text="x")) for i in range(20)))
    assert up._pending == {}


async def test_timeout_raises_and_cleans_up(up):
    t0 = time.perf_counter()
    with pytest.raises(TimeoutError):
        await up.request(call(1, "slow", seconds=5), timeout=0.5)
    assert time.perf_counter() - t0 < 1.5
    assert up._pending == {}
    # The server is still healthy: the next call works.
    assert text_of(await up.request(call(2, "echo", text="still alive"))) == "still alive"


# ---------- Step 4: server crash ----------


async def test_crash_wakes_waiting_callers(up):
    pending_call = asyncio.create_task(up.request(call(1, "slow", seconds=5)))
    await asyncio.sleep(0.3)
    up.proc.kill()

    t0 = time.perf_counter()
    with pytest.raises(ConnectionError):
        await pending_call
    assert time.perf_counter() - t0 < 2  # woken promptly, not after the 60 s timeout
    assert up._pending == {}


async def test_request_after_crash_fails_fast(up):
    up.proc.kill()
    await up.wait_closed()
    with pytest.raises(ConnectionError):
        await up.request(call(1, "echo", text="anyone?"), timeout=5)


# ---------- reader robustness + routing ----------

# A raw fake server: prints a notification and a garbage line, then answers every request.
RAW_SERVER = r"""
import json, sys
print(json.dumps({"jsonrpc": "2.0", "method": "notifications/message", "params": {"x": 1}}))
print("this is not json")
sys.stdout.flush()
for line in sys.stdin:
    msg = json.loads(line)
    if "id" in msg and "method" in msg:
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"ok": True}}))
        sys.stdout.flush()
"""


async def test_server_messages_go_to_on_message_and_garbage_is_skipped():
    received: list[bytes] = []

    async def collect(line: bytes) -> None:
        received.append(line)

    server = Upstream("raw", [sys.executable, "-c", RAW_SERVER], on_message=collect)
    await server.start()
    try:
        reply = await server.request(req(42, "ping"), timeout=5)  # reader survived the garbage
        assert json.loads(reply) == {"jsonrpc": "2.0", "id": 42, "result": {"ok": True}}
        assert len(received) == 1
        assert json.loads(received[0])["method"] == "notifications/message"
    finally:
        await server.stop()
