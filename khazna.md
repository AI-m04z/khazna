# خزنة · khazna

A key-value store whose only interesting promise is that it does not lose acknowledged writes when the process is killed.

![The crash test, run on this machine](docs/screenshots/khazna-crash.png)

```
$ python -m khazna.cli crash-test
kill -9 during 2000 acknowledged writes
  writes_acknowledged    2000
  keys_after_restart     2000
  missing                0
  corrupt                0
  truncated_bytes        0
  verdict                PASS

torn write at the tail
  keys_before_corruption 100
  keys_after_recovery    100
  torn_bytes_dropped     30
  verdict                PASS
```

**The problem it solves.** Every toy key-value store works until the machine dies mid-write. The failure that actually matters is the torn write: half a record on disk, a length header pointing at bytes that are not there, and a store that either crashes on restart or, worse, loads garbage. This one makes the durability guarantee explicit, implements it in about 250 lines, and proves it with a real `SIGKILL` rather than a clean shutdown.

**Who would use it.** Anyone learning how storage engines work, and anyone who needs a small embedded store with a defensible answer to "what happens if we lose power?" It is also a straight answer to the classic interview question: show me a log-structured store with recovery.

## How durability is achieved

```
record on disk:
  +----------+----------+---------------------------+
  | length   | crc32    | payload (JSON)            |
  | uint32   | uint32   | length bytes              |
  +----------+----------+---------------------------+

write path:   append frame -> fsync -> apply to memory -> acknowledge
recovery:     read frames from offset 0, verify each checksum,
              stop at the first short / oversized / bad record,
              truncate the file at the last good offset
```

Three properties fall out of that:

1. **An acknowledged write survives `SIGKILL`.** The client is only told OK after the frame is on disk (`fsync`), so a kill cannot take back a promise that was already made.
2. **A torn tail is discarded, not loaded.** The first frame that fails its length or checksum check ends recovery, and the file is truncated there. Half a record is never interpreted as data.
3. **Compaction is atomic.** Live records are written to a temp file, fsynced, then `os.replace`d over the log, so a crash during compaction leaves either the old log or the new one.

## Performance

`python -m khazna.cli bench --ops 20000 --clients 8`, one machine, local loopback:

| mode | ops | ops/sec | p50 | p95 | p99 |
| --- | --- | --- | --- | --- | --- |
| fsync on | 20,000 | 10,885 | 0.694 ms | 1.260 ms | 1.826 ms |
| fsync off | 20,000 | 41,736 | 0.165 ms | 0.433 ms | 0.794 ms |

That 3.8× gap is the price of the guarantee, and it is the number worth knowing before you turn `--no-fsync` on. With fsync off the store is faster and no longer durable: it will survive a process crash (the bytes are in the page cache) but not a power loss.

## Quickstart

```bash
git clone <this repo> && cd khazna
python -m khazna.cli serve --port 6380          # terminal 1
python -m khazna.cli set greeting "صباح الخير"   # terminal 2
python -m khazna.cli get greeting
python -m khazna.cli stats
python -m unittest discover -s tests            # 34 tests, includes the SIGKILL test
python -m khazna.cli crash-test                 # the demo above
python -m khazna.cli bench --ops 20000
```

No dependencies. Python 3.10+, standard library only.

## Protocol

Text over TCP, one command per line, replies start with `+`:

| command | reply |
| --- | --- |
| `SET key value [EX seconds]` | `+OK` |
| `GET key` | `+value` or `+NIL` |
| `DEL key` | `+1` or `+0` |
| `TTL key` | `+seconds`, `+-1` (no expiry), `+-2` (missing) |
| `KEYS` | `+key1,key2,...` |
| `STATS` | `+{json}` |
| `COMPACT` | `+{"live_records":n,...}` |
| `PING` / `QUIT` | `+PONG` / `+BYE` |

## Design decisions worth arguing about

**A log, not a B-tree.** An append-only log makes the durability story provable in a paragraph: the newest state is at the end, recovery is a sequential scan, and a torn write is a suffix. A B-tree is the right answer for random reads at scale and the wrong answer for a project whose point is crash safety.

**Checksums per record, not per file.** A whole-file checksum tells you the file is broken but not where; a per-record checksum lets recovery stop at the first bad frame and keep everything before it.

**Log first, then memory.** The apply-to-memory step happens after the append, so a crash between them leaves a log that is ahead of memory, which recovery fixes. The other order would lose the write.

**Compaction is not a background thread.** It is a blocking command with an explicit trigger. A background compactor is more realistic and adds a concurrency bug surface this project does not need to demonstrate.

**`--no-fsync` is a flag, not a default.** The fast path is available, documented, and measured, but you have to ask for it.

## Limits

- The whole dataset must fit in memory. The log is on disk; the index is not.
- Compaction blocks reads and writes while it runs.
- No replication, no transactions across keys, no crash safety for concurrent compactions (there is only one).
- Recovery is a full scan: fine at a few hundred thousand records, not at a billion.
- The server is threaded but the store serialises every operation behind one lock. That is why the fsync-off numbers stop at ~42k ops/sec on one core.

## Next

- A hash-indexed log with a sparse in-memory index, so the dataset can exceed RAM.
- Group commit: batch fsyncs across concurrent writers, which is where real stores recover most of the durability cost.
- A snapshot plus tail-log design, so recovery does not have to read the whole history.

## Licence

MIT.
