"""Kill the server with SIGKILL in the middle of a write load and check the data.

This is the test the whole project exists for. A clean shutdown proves nothing;
SIGKILL does not let the process flush, close files or run destructors, so
whatever is on disk is exactly what the durability guarantees bought.

Run: python -m khazna.cli crash-test
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .client import Client, wait_until_ready


def _spawn(path: Path, port: int, fsync: bool) -> subprocess.Popen:
    args = [sys.executable, "-m", "khazna.cli", "serve",
            "--path", str(path), "--port", str(port)]
    if not fsync:
        args.append("--no-fsync")
    return subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def run(ops: int = 2000, port: int = 6391, fsync: bool = True) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="khazna-crash-"))
    log = tmp / "data.log"
    written: dict[str, str] = {}

    server = _spawn(log, port, fsync)
    if not wait_until_ready("127.0.0.1", port):
        server.kill()
        raise RuntimeError("server did not start: %s"
                           % (server.stderr.read().decode() if server.stderr else ""))

    client = Client("127.0.0.1", port)
    for i in range(ops):
        key, value = "k%d" % i, "v%d-%s" % (i, "x" * 40)
        client.set(key, value)          # every one of these was acknowledged
        written[key] = value

    # SIGKILL: no flush, no close, no cleanup. What is on disk is what we have.
    os.kill(server.pid, signal.SIGKILL)
    server.wait(timeout=10)
    log_size_before = log.stat().st_size

    restarted = _spawn(log, port, fsync)
    if not wait_until_ready("127.0.0.1", port):
        restarted.kill()
        raise RuntimeError("server did not restart")
    check = Client("127.0.0.1", port)
    recovered_keys = check.command("KEYS").split(",") if check.command("KEYS") else []
    stats = check.command("STATS")

    missing = [k for k in written if k not in recovered_keys]
    corrupt = [k for k in written
               if k in recovered_keys and check.get(k) != written[k]]
    sample_ok = all(check.get(k) == written[k] for k in list(written)[:50])
    check.close()
    client.close()
    restarted.kill()
    restarted.wait(timeout=10)

    import json
    parsed = json.loads(stats)
    return {
        "writes_acknowledged": len(written),
        "keys_after_restart": len(recovered_keys),
        "missing": len(missing),
        "corrupt": len(corrupt),
        "sample_values_match": sample_ok,
        "truncated_bytes": parsed.get("truncated_bytes", 0),
        "recovered_records": parsed.get("recovered_records", 0),
        "log_bytes": log_size_before,
        "fsync": fsync,
        "verdict": "PASS" if not missing and not corrupt and sample_ok else "FAIL",
    }


def torn_tail_demo(port: int = 6392) -> dict:
    """Append half a record to a healthy log and prove recovery drops it."""
    tmp = Path(tempfile.mkdtemp(prefix="khazna-torn-"))
    log = tmp / "data.log"
    server = _spawn(log, port, True)
    if not wait_until_ready("127.0.0.1", port):
        server.kill()
        raise RuntimeError("server did not start")
    client = Client("127.0.0.1", port)
    for i in range(100):
        client.set("k%d" % i, "v%d" % i)
    client.close()
    server.kill()
    server.wait(timeout=10)

    healthy_size = log.stat().st_size
    with open(log, "ab") as fh:               # a half-written record, as a crash leaves
        fh.write(b"\x40\x00\x00\x00\xde\xad\xbe\xef" + b'{"op":"set","k":"half"')

    restarted = _spawn(log, port, True)
    if not wait_until_ready("127.0.0.1", port):
        restarted.kill()
        raise RuntimeError("server did not restart")
    check = Client("127.0.0.1", port)
    keys = check.command("KEYS").split(",")
    stats = json.loads(check.command("STATS"))
    check.close()
    restarted.kill()
    restarted.wait(timeout=10)
    return {
        "keys_before_corruption": 100,
        "keys_after_recovery": len([k for k in keys if k]),
        "torn_bytes_dropped": stats.get("truncated_bytes", 0),
        "log_bytes_healthy": healthy_size,
        "verdict": "PASS" if len([k for k in keys if k]) == 100 else "FAIL",
    }


import json  # noqa: E402  (kept at the bottom so the demo reads top-down)
