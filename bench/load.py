"""Measure Guard's overhead: the same calls, direct to the echo server vs through Guard.

    uv run python bench/load.py              # 3,000 calls per mode
    uv run python bench/load.py -n 10000 --write

Method: both servers run at the same time and calls ALTERNATE between them
(direct, guard, guard, direct, ...). Anything that drifts over time (CPU frequency, other
programs, a VM warming up) then hits both modes equally instead of looking like Guard's
cost. Each pair of calls gives one paired overhead sample = guard - direct.

A tiny raw JSON-RPC client (no SDK) keeps the client's own cost as small as possible.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ECHO = [sys.executable, str(ROOT / "tests" / "fakes" / "echo_server.py")]
GUARD = [sys.executable, "-m", "mcpguard.cli", "run", "--log-level", "warning", "--"]
CALL = {"name": "echo", "arguments": {"text": "ping"}}


class RawClient:
    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self.proc = proc
        self.next_id = 0

    @classmethod
    async def spawn(cls, cmd: list[str]) -> RawClient:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=16 * 1024 * 1024,
        )
        client = cls(proc)
        await client.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "bench", "version": "0"},
            },
        )
        await client.notify("notifications/initialized")
        return client

    async def request(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        msg = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        if params is not None:
            msg["params"] = params
        self.proc.stdin.write(json.dumps(msg).encode() + b"\n")
        await self.proc.stdin.drain()
        reply = json.loads(await self.proc.stdout.readline())
        assert reply.get("id") == self.next_id, reply
        return reply

    async def notify(self, method: str) -> None:
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}).encode() + b"\n")
        await self.proc.stdin.drain()

    async def timed_call(self) -> float:
        t0 = time.perf_counter_ns()
        await self.request("tools/call", CALL)
        return (time.perf_counter_ns() - t0) / 1e6  # ms

    async def close(self) -> None:
        self.proc.stdin.close()
        await self.proc.wait()


def pct(samples: list[float], p: float) -> float:
    return statistics.quantiles(samples, n=1000, method="inclusive")[int(p * 10) - 1]


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=3000, help="measured calls per mode")
    ap.add_argument("--warmup", type=int, default=300)
    ap.add_argument("--write", action="store_true", help="append the result to bench/BENCH.md")
    args = ap.parse_args()

    direct = await RawClient.spawn(ECHO)
    guard = await RawClient.spawn(GUARD + ECHO)

    for _ in range(args.warmup):
        await direct.timed_call()
        await guard.timed_call()

    d_samples, g_samples, paired = [], [], []
    for i in range(args.n):
        # Flip the order every pair so neither mode always goes first.
        if i % 2 == 0:
            d = await direct.timed_call()
            g = await guard.timed_call()
        else:
            g = await guard.timed_call()
            d = await direct.timed_call()
        d_samples.append(d)
        g_samples.append(g)
        paired.append(g - d)

    await direct.close()
    await guard.close()

    table = [
        "| Percentile | Direct (ms) | Through Guard (ms) | Overhead (ms) |",
        "| --- | --- | --- | --- |",
    ]
    for label, p in (("p50", 50), ("p90", 90), ("p99", 99)):
        d, g = pct(d_samples, p), pct(g_samples, p)
        table.append(f"| {label} | {d:.3f} | {g:.3f} | {g - d:+.3f} |")
    summary = f"Median paired overhead: {statistics.median(paired):+.3f} ms per call"
    print("\n".join(table) + "\n\n" + summary)

    if args.write:
        out = ROOT / "bench" / "BENCH.md"
        header = (
            ""
            if out.exists()
            else "# Benchmarks\n\nSequential `tools/call` to the echo server, "
            "direct and through Guard interleaved.\n"
        )
        env = (
            f"{time.strftime('%Y-%m-%d')} · {platform.system()} {platform.machine()} · "
            f"Python {platform.python_version()} · n={args.n}"
        )
        with out.open("a") as f:
            f.write(f"{header}\n## {env}\n\n" + "\n".join(table) + f"\n\n{summary}\n")
        print(f"\nappended to {out.relative_to(ROOT)}")


if __name__ == "__main__":
    asyncio.run(main())
