"""Command line entry point: serve, get, set, bench, crash-test."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOG = ROOT / "data" / "data.log"
DEFAULT_PORT = 6380


def cmd_serve(args: argparse.Namespace) -> int:
    from .server import serve
    serve(args.path, args.host, args.port, fsync=not args.no_fsync)
    return 0


def cmd_set(args: argparse.Namespace) -> int:
    from .client import Client
    with Client(args.host, args.port) as client:
        client.set(args.key, args.value, args.ttl)
    print("OK")
    return 0


def cmd_get(args: argparse.Namespace) -> int:
    from .client import Client
    with Client(args.host, args.port) as client:
        value = client.get(args.key)
    if value is None:
        print("NIL")
        return 1
    print(value)
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    from .client import Client
    with Client(args.host, args.port) as client:
        print(client.command("STATS"))
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    """Benchmark a server this command starts and stops, so the number is
    reproducible and does not depend on something already running."""
    import subprocess
    import tempfile
    import time

    from . import bench
    from .client import wait_until_ready

    path = Path(tempfile.mkdtemp(prefix="khazna-bench-")) / "data.log"
    results = {}
    for label, fsync in (("fsync on", True), ("fsync off", False)):
        port = args.port if label == "fsync on" else args.port + 1
        server = subprocess.Popen(
            [sys.executable, "-m", "khazna.cli", "serve", "--path", str(path),
             "--port", str(port)] + ([] if fsync else ["--no-fsync"]),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not wait_until_ready("127.0.0.1", port):
            server.kill()
            raise SystemExit("server did not start")
        result = bench.run("127.0.0.1", port, ops=args.ops, clients=args.clients)
        result["fsync"] = fsync
        results[label] = result
        server.terminate()
        server.wait(timeout=10)
        time.sleep(0.2)

    print("| mode | ops | ops/sec | p50 ms | p95 ms | p99 ms | mean ms |")
    print("| --- | --- | --- | --- | --- | --- | --- |")
    for label, row in results.items():
        print("| %s | %d | %s | %.3f | %.3f | %.3f | %.3f |"
              % (label, row["ops"], "{:,}".format(row["ops_per_sec"]), row["p50_ms"],
                 row["p95_ms"], row["p99_ms"], row["mean_ms"]))
    if args.json:
        print(json.dumps(results, indent=2))
    return 0


def cmd_crash(args: argparse.Namespace) -> int:
    from . import crash_test
    print("kill -9 during %d acknowledged writes" % args.ops)
    result = crash_test.run(ops=args.ops)
    for key, value in result.items():
        print("  %-22s %s" % (key, value))
    print("\ntorn write at the tail")
    torn = crash_test.torn_tail_demo()
    for key, value in torn.items():
        print("  %-22s %s" % (key, value))
    ok = result["verdict"] == "PASS" and torn["verdict"] == "PASS"
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="khazna", description="crash-safe key-value store")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="start the server")
    serve.add_argument("--path", default=str(DEFAULT_LOG))
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    serve.add_argument("--no-fsync", action="store_true",
                       help="skip fsync (faster, and no longer durable)")
    serve.set_defaults(func=cmd_serve)

    setter = sub.add_parser("set", help="set a key on a running server")
    setter.add_argument("key")
    setter.add_argument("value")
    setter.add_argument("--ttl", type=float)
    setter.add_argument("--host", default="127.0.0.1")
    setter.add_argument("--port", type=int, default=DEFAULT_PORT)
    setter.set_defaults(func=cmd_set)

    getter = sub.add_parser("get", help="get a key from a running server")
    getter.add_argument("key")
    getter.add_argument("--host", default="127.0.0.1")
    getter.add_argument("--port", type=int, default=DEFAULT_PORT)
    getter.set_defaults(func=cmd_get)

    stats = sub.add_parser("stats", help="server statistics")
    stats.add_argument("--host", default="127.0.0.1")
    stats.add_argument("--port", type=int, default=DEFAULT_PORT)
    stats.set_defaults(func=cmd_stats)

    bench_parser = sub.add_parser("bench", help="throughput and latency, fsync on and off")
    bench_parser.add_argument("--ops", type=int, default=20000)
    bench_parser.add_argument("--clients", type=int, default=8)
    bench_parser.add_argument("--port", type=int, default=6390)
    bench_parser.add_argument("--json", action="store_true")
    bench_parser.set_defaults(func=cmd_bench)

    crash = sub.add_parser("crash-test", help="SIGKILL during writes, then verify")
    crash.add_argument("--ops", type=int, default=2000)
    crash.set_defaults(func=cmd_crash)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
