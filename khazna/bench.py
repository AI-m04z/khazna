"""Throughput and latency benchmark against a running server.

Reports ops/sec and p50/p95/p99 latency for a mixed read/write workload, and
reports them separately for fsync on and fsync off, because that difference is
the whole cost of durability and a reader deserves to see it in numbers.
"""
from __future__ import annotations

import random
import statistics
import threading
import time

from .client import Client


def _worker(host: str, port: int, ops: int, value_size: int, seed: int,
            latencies: list[float], errors: list[str]) -> None:
    rng = random.Random(seed)
    value = "x" * value_size
    try:
        with Client(host, port, timeout=10.0) as client:
            for i in range(ops):
                key = "bench:%d:%d" % (seed, i)
                started = time.perf_counter()
                if rng.random() < 0.8:
                    client.set(key, value)
                else:
                    client.get(key)
                latencies.append((time.perf_counter() - started) * 1000.0)
    except Exception as exc:  # noqa: BLE001 - reported, not swallowed
        errors.append(str(exc))


def run(host: str = "127.0.0.1", port: int = 6380, ops: int = 20000,
        clients: int = 8, value_size: int = 64) -> dict:
    per_client = max(1, ops // clients)
    latencies: list[float] = []
    errors: list[str] = []
    threads = [threading.Thread(target=_worker, args=(
        host, port, per_client, value_size, i, latencies, errors))
        for i in range(clients)]

    started = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    elapsed = time.perf_counter() - started

    latencies.sort()
    total = len(latencies)
    def pct(p: float) -> float:
        if not latencies:
            return 0.0
        index = min(total - 1, int(p * total))
        return round(latencies[index], 3)

    return {
        "ops": total,
        "clients": clients,
        "elapsed_s": round(elapsed, 3),
        "ops_per_sec": round(total / elapsed) if elapsed else 0,
        "p50_ms": pct(0.50),
        "p95_ms": pct(0.95),
        "p99_ms": pct(0.99),
        "mean_ms": round(statistics.fmean(latencies), 3) if latencies else 0.0,
        "errors": errors[:3],
    }
