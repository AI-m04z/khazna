"""A crash-safe key-value store: append-only log, checksummed records, recovery.

The interesting part of a key-value store is not the dictionary. It is what
happens when the process dies halfway through a write. This module makes one
promise and tests it with a real SIGKILL: **every write the client was told
succeeded is still there after a crash, and a torn write at the tail is
discarded instead of corrupting the store.**

Record layout, little-endian:

    +----------+----------+------------------+
    | length   | crc32    | payload (JSON)   |
    | uint32   | uint32   | length bytes     |
    +----------+----------+------------------+

The checksum covers the payload only. On recovery the reader walks records from
the start; the first record that is short, oversized or fails its checksum is
treated as a torn tail, and the file is truncated to the last good offset. That
is the whole recovery story, and it is why a crash can lose the last unacknowledged
write but never an acknowledged one.
"""
from __future__ import annotations

import json
import os
import threading
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HEADER = 8
MAX_RECORD = 64 * 1024 * 1024  # refuse absurd lengths instead of allocating them


@dataclass
class Stats:
    sets: int = 0
    gets: int = 0
    deletes: int = 0
    misses: int = 0
    expired: int = 0
    compactions: int = 0
    recovered_records: int = 0
    truncated_bytes: int = 0

    def to_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class Store:
    path: Path
    fsync: bool = True
    _data: dict[str, tuple[bytes, float | None]] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock)
    _file: Any = None
    stats: Stats = field(default_factory=Stats)
    _closed: bool = False

    # ------------------------------------------------------------- lifecycle

    def __post_init__(self) -> None:
        self.path = Path(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._recover()
        self._file = open(self.path, "ab", buffering=0)

    def _recover(self) -> None:
        if not self.path.exists():
            self.path.touch()
            return
        good_offset = 0
        with open(self.path, "rb") as fh:
            while True:
                header = fh.read(HEADER)
                if len(header) < HEADER:
                    break
                length = int.from_bytes(header[:4], "little")
                checksum = int.from_bytes(header[4:], "little")
                if length > MAX_RECORD:
                    break
                payload = fh.read(length)
                if len(payload) < length:
                    break
                if zlib.crc32(payload) & 0xFFFFFFFF != checksum:
                    break
                self._apply(json.loads(payload.decode("utf-8")))
                good_offset = fh.tell()
                self.stats.recovered_records += 1
        size = self.path.stat().st_size
        if good_offset < size:
            # Torn tail from a crash mid-write: drop it rather than trust it.
            with open(self.path, "r+b") as fh:
                fh.truncate(good_offset)
            self.stats.truncated_bytes = size - good_offset

    def close(self) -> None:
        with self._lock:
            if self._file:
                self._file.flush()
                os.fsync(self._file.fileno())
                self._file.close()
                self._file = None
            self._closed = True

    # -------------------------------------------------------------- internals

    def _apply(self, record: dict) -> None:
        key = record["k"]
        if record["op"] == "set":
            expires = record.get("e")
            self._data[key] = (record["v"].encode("utf-8"), expires)
        elif record["op"] == "del":
            self._data.pop(key, None)

    def _append(self, record: dict) -> None:
        payload = json.dumps(record, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        checksum = zlib.crc32(payload) & 0xFFFFFFFF
        frame = len(payload).to_bytes(4, "little") + checksum.to_bytes(4, "little") + payload
        self._file.write(frame)
        if self.fsync:
            self._file.flush()
            os.fsync(self._file.fileno())

    def _expired(self, key: str) -> bool:
        entry = self._data.get(key)
        if entry is None:
            return False
        expires = entry[1]
        if expires is not None and expires <= time.time():
            self._data.pop(key, None)
            self.stats.expired += 1
            return True
        return False

    # ---------------------------------------------------------------- public

    def set(self, key: str, value: str, ttl: float | None = None) -> None:
        if not key:
            raise ValueError("empty key")
        with self._lock:
            expires = time.time() + ttl if ttl else None
            record = {"op": "set", "k": key, "v": value}
            if expires:
                record["e"] = expires
            self._append(record)          # log first, then memory: a crash between
            self._apply(record)           # the two is repaired by recovery
            self.stats.sets += 1

    def get(self, key: str) -> str | None:
        with self._lock:
            self.stats.gets += 1
            if self._expired(key):
                self.stats.misses += 1
                return None
            entry = self._data.get(key)
            if entry is None:
                self.stats.misses += 1
                return None
            return entry[0].decode("utf-8")

    def delete(self, key: str) -> bool:
        with self._lock:
            record = {"op": "del", "k": key}
            self._append(record)
            existed = key in self._data
            self._apply(record)
            self.stats.deletes += 1
            return existed

    def ttl(self, key: str) -> float | None:
        with self._lock:
            if self._expired(key):
                return -2.0
            entry = self._data.get(key)
            if entry is None:
                return -2.0
            if entry[1] is None:
                return None
            return max(0.0, entry[1] - time.time())

    def keys(self) -> list[str]:
        with self._lock:
            return [k for k in list(self._data) if not self._expired(k)]

    def __len__(self) -> int:
        return len(self.keys())

    def compact(self) -> dict:
        """Rewrite the log with only live records, atomically.

        The temp file is fsynced and renamed over the log, so a crash during
        compaction leaves either the old log or the new one, never a mixture.
        """
        with self._lock:
            tmp = self.path.with_suffix(".compact")
            with open(tmp, "wb") as fh:
                live = 0
                for key in list(self._data):
                    if self._expired(key):
                        continue
                    value, expires = self._data[key]
                    record = {"op": "set", "k": key, "v": value.decode("utf-8")}
                    if expires:
                        record["e"] = expires
                    payload = json.dumps(record, separators=(",", ":"),
                                         ensure_ascii=False).encode("utf-8")
                    frame = (len(payload).to_bytes(4, "little")
                             + (zlib.crc32(payload) & 0xFFFFFFFF).to_bytes(4, "little")
                             + payload)
                    fh.write(frame)
                    live += 1
                fh.flush()
                os.fsync(fh.fileno())
            before = self.path.stat().st_size
            os.replace(tmp, self.path)
            if self._file:
                self._file.close()
            self._file = open(self.path, "ab", buffering=0)
            self.stats.compactions += 1
            return {"live_records": live, "bytes_before": before,
                    "bytes_after": self.path.stat().st_size}
