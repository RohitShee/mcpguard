# Benchmarks

Sequential `tools/call` to the echo server.

## 2026-12-12 · Linux x86_64 · Python 3.12.13 · n=3000

| Percentile | Direct (ms) | Through Guard (ms) | Overhead (ms) |
| --- | --- | --- | --- |
| p50 | 1.592 | 1.714 | +0.122 |
| p90 | 2.334 | 2.589 | +0.255 |
| p99 | 3.454 | 3.713 | +0.259 |

Median paired overhead: +0.125 ms per call

## 2026-12-15 · Linux x86_64 · Python 3.12.13 · n=3000

| Percentile | Direct (ms) | Through Guard (ms) | Overhead (ms) |
| --- | --- | --- | --- |
| p50 | 1.710 | 1.971 | +0.261 |
| p90 | 2.291 | 2.662 | +0.371 |
| p99 | 3.371 | 3.589 | +0.219 |

Median paired overhead: +0.254 ms per call
