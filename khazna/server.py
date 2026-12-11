"""A line-based TCP server in front of the store.

Protocol (text, CRLF, one command per line):

    SET key value [EX seconds]   -> +OK
    GET key                      -> +VALUE  | +NIL
    DEL key                      -> +1 | +0
    TTL key                      -> +<seconds> | +-1 (no expiry) | +-2 (missing)
    KEYS                         -> +key1,key2,...
    STATS                        -> +{json}
    COMPACT                      -> +{"live_records":...}
    PING                         -> +PONG
    QUIT                         -> +BYE

Values are UTF-8 text and may contain spaces; the rest of the line after the key
is the value. Simple on purpose: the interesting engineering in this project is
durability, not a wire format.
"""
from __future__ import annotations

import json
import socketserver
import threading
from pathlib import Path

from .store import Store


class Handler(socketserver.StreamRequestHandler):
    store: Store

    def _reply(self, text: str) -> None:
        self.wfile.write((text + "\n").encode("utf-8"))

    def handle(self) -> None:
        while True:
            line = self.rfile.readline()
            if not line:
                return
            try:
                command, response, stop = self.dispatch(line.decode("utf-8").strip())
            except Exception as exc:  # never let one bad command kill the connection
                command, response, stop = "?", "+ERR %s" % exc, False
            self._reply(response)
            if stop:
                return

    def dispatch(self, line: str) -> tuple[str, str, bool]:
        if not line:
            return "", "+ERR empty command", False
        parts = line.split(" ", 2)
        verb = parts[0].upper()

        if verb == "PING":
            return verb, "+PONG", False
        if verb == "QUIT":
            return verb, "+BYE", True
        if verb == "SET":
            if len(parts) < 3:
                return verb, "+ERR usage: SET key value [EX seconds]", False
            key, rest = parts[1], parts[2]
            ttl = None
            if " EX " in " " + rest:
                value, _, ttl_text = rest.rpartition(" EX ")
                try:
                    ttl = float(ttl_text)
                except ValueError:
                    return verb, "+ERR EX needs a number", False
                rest = value
            self.store.set(key, rest, ttl)
            return verb, "+OK", False
        if verb == "GET":
            if len(parts) < 2:
                return verb, "+ERR usage: GET key", False
            value = self.store.get(parts[1])
            return verb, "+NIL" if value is None else "+" + value, False
        if verb == "DEL":
            if len(parts) < 2:
                return verb, "+ERR usage: DEL key", False
            return verb, "+1" if self.store.delete(parts[1]) else "+0", False
        if verb == "TTL":
            if len(parts) < 2:
                return verb, "+ERR usage: TTL key", False
            value = self.store.ttl(parts[1])
            if value is None:
                return verb, "+-1", False
            return verb, "+%d" % value, False
        if verb == "KEYS":
            return verb, "+" + ",".join(self.store.keys()), False
        if verb == "STATS":
            payload = self.store.stats.to_dict()
            payload["keys"] = len(self.store)
            payload["log_bytes"] = self.store.path.stat().st_size
            return verb, "+" + json.dumps(payload, separators=(",", ":")), False
        if verb == "COMPACT":
            return verb, "+" + json.dumps(self.store.compact()), False
        return verb, "+ERR unknown command %s" % parts[0], False


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address: tuple[str, int], store: Store):
        handler = type("BoundHandler", (Handler,), {"store": store})
        super().__init__(address, handler)
        self.store = store
        self._thread: threading.Thread | None = None

    def start_background(self) -> "Server":
        self._thread = threading.Thread(target=self.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.shutdown()
        self.server_close()
        self.store.close()


def serve(path: str | Path, host: str = "127.0.0.1", port: int = 6380,
          fsync: bool = True) -> None:
    store = Store(Path(path), fsync=fsync)
    server = Server((host, port), store)
    print("khazna: %d keys recovered, listening on %s:%d (fsync=%s, ctrl-c to stop)"
          % (len(store), host, port, fsync))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        server.server_close()
        store.close()
