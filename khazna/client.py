"""A minimal client, used by the CLI, the benchmark and the crash test."""
from __future__ import annotations

import socket
from dataclasses import dataclass


@dataclass
class Client:
    host: str = "127.0.0.1"
    port: int = 6380
    timeout: float = 5.0

    def __post_init__(self) -> None:
        self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self._reader = self._sock.makefile("rb")

    def command(self, line: str) -> str:
        self._sock.sendall((line + "\n").encode("utf-8"))
        reply = self._reader.readline()
        if not reply:
            raise ConnectionError("server closed the connection")
        text = reply.decode("utf-8").rstrip("\n")
        if text.startswith("+ERR"):
            raise ValueError(text[1:])
        return text[1:] if text.startswith("+") else text

    def set(self, key: str, value: str, ttl: float | None = None) -> None:
        self.command("SET %s %s%s" % (key, value, " EX %g" % ttl if ttl else ""))

    def get(self, key: str) -> str | None:
        value = self.command("GET %s" % key)
        return None if value == "NIL" else value

    def delete(self, key: str) -> bool:
        return self.command("DEL %s" % key) == "1"

    def close(self) -> None:
        try:
            self.command("QUIT")
        except (ConnectionError, OSError):
            pass
        self._reader.close()
        self._sock.close()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def wait_until_ready(host: str, port: int, attempts: int = 100) -> bool:
    import time
    for _ in range(attempts):
        try:
            with Client(host, port, timeout=0.5) as client:
                if client.command("PING") == "PONG":
                    return True
        except OSError:
            time.sleep(0.05)
    return False
