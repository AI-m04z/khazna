import os
import tempfile
import threading
import unittest
from pathlib import Path

from khazna.store import HEADER, Store


def temp_store(**kwargs) -> Store:
    tmp = tempfile.mkdtemp(prefix="khazna-test-")
    return Store(Path(tmp) / "data.log", **kwargs)


class StoreBasicsTest(unittest.TestCase):
    def setUp(self):
        self.store = temp_store()

    def tearDown(self):
        self.store.close()

    def test_set_and_get(self):
        self.store.set("name", "moaz")
        self.assertEqual(self.store.get("name"), "moaz")

    def test_get_missing_is_none(self):
        self.assertIsNone(self.store.get("nope"))

    def test_overwrite(self):
        self.store.set("k", "one")
        self.store.set("k", "two")
        self.assertEqual(self.store.get("k"), "two")
        self.assertEqual(len(self.store), 1)

    def test_delete(self):
        self.store.set("k", "v")
        self.assertTrue(self.store.delete("k"))
        self.assertIsNone(self.store.get("k"))
        self.assertFalse(self.store.delete("k"))

    def test_empty_key_is_refused(self):
        with self.assertRaises(ValueError):
            self.store.set("", "v")

    def test_values_with_spaces_and_arabic(self):
        self.store.set("greeting", "صباح الخير يا قاهرة")
        self.assertEqual(self.store.get("greeting"), "صباح الخير يا قاهرة")

    def test_keys_listing(self):
        self.store.set("a", "1")
        self.store.set("b", "2")
        self.assertEqual(sorted(self.store.keys()), ["a", "b"])

    def test_stats_count_operations(self):
        self.store.set("a", "1")
        self.store.get("a")
        self.store.get("missing")
        self.assertEqual(self.store.stats.sets, 1)
        self.assertEqual(self.store.stats.gets, 2)
        self.assertEqual(self.store.stats.misses, 1)


class TTLTest(unittest.TestCase):
    def setUp(self):
        self.store = temp_store()

    def tearDown(self):
        self.store.close()

    def test_expiry(self):
        self.store.set("k", "v", ttl=0.05)
        self.assertEqual(self.store.get("k"), "v")
        import time
        time.sleep(0.08)
        self.assertIsNone(self.store.get("k"))
        self.assertEqual(self.store.stats.expired, 1)

    def test_ttl_reporting(self):
        self.store.set("k", "v", ttl=100)
        self.assertGreater(self.store.ttl("k"), 90)
        self.store.set("forever", "v")
        self.assertIsNone(self.store.ttl("forever"))
        self.assertEqual(self.store.ttl("missing"), -2.0)

    def test_expired_keys_are_not_listed(self):
        import time
        self.store.set("gone", "v", ttl=0.02)
        self.store.set("here", "v")
        time.sleep(0.05)
        self.assertEqual(self.store.keys(), ["here"])


class PersistenceTest(unittest.TestCase):
    def test_reopen_recovers_data(self):
        tmp = Path(tempfile.mkdtemp(prefix="khazna-test-")) / "data.log"
        store = Store(tmp)
        for i in range(50):
            store.set("k%d" % i, "v%d" % i)
        store.delete("k0")
        store.close()

        again = Store(tmp)
        self.assertEqual(len(again), 49)
        self.assertEqual(again.get("k49"), "v49")
        self.assertIsNone(again.get("k0"))
        self.assertEqual(again.stats.recovered_records, 51)
        again.close()

    def test_torn_tail_is_truncated(self):
        tmp = Path(tempfile.mkdtemp(prefix="khazna-test-")) / "data.log"
        store = Store(tmp)
        for i in range(10):
            store.set("k%d" % i, "v%d" % i)
        store.close()
        healthy = tmp.stat().st_size
        with open(tmp, "ab") as fh:
            fh.write(b"\x20\x00\x00\x00\x00\x00\x00\x00" + b'{"op":"set","k":"tor')

        again = Store(tmp)
        self.assertEqual(len(again), 10)
        self.assertEqual(again.stats.truncated_bytes, 28)
        self.assertEqual(tmp.stat().st_size, healthy)
        again.close()

    def test_corrupt_payload_stops_at_the_bad_record(self):
        tmp = Path(tempfile.mkdtemp(prefix="khazna-test-")) / "data.log"
        store = Store(tmp)
        for i in range(5):
            store.set("k%d" % i, "v%d" % i)
        store.close()
        raw = bytearray(tmp.read_bytes())
        raw[HEADER + 5] ^= 0xFF          # flip a byte inside the first payload
        tmp.write_bytes(bytes(raw))

        again = Store(tmp)
        self.assertEqual(len(again), 0, "a bad checksum invalidates that record")
        self.assertGreater(again.stats.truncated_bytes, 0)
        again.close()

    def test_absurd_length_header_is_refused(self):
        tmp = Path(tempfile.mkdtemp(prefix="khazna-test-")) / "data.log"
        tmp.write_bytes((0xFFFFFFFF).to_bytes(4, "little") + b"\x00\x00\x00\x00")
        store = Store(tmp)
        self.assertEqual(len(store), 0)
        store.close()


class CompactionTest(unittest.TestCase):
    def test_compaction_keeps_live_data_and_shrinks_the_log(self):
        tmp = Path(tempfile.mkdtemp(prefix="khazna-test-")) / "data.log"
        store = Store(tmp)
        for i in range(200):
            store.set("k", "value-%d" % i)     # 200 writes, one live key
        for i in range(50):
            store.set("dead%d" % i, "x")
            store.delete("dead%d" % i)
        store.set("keep", "me")
        before = tmp.stat().st_size
        result = store.compact()
        self.assertLess(result["bytes_after"], before / 10)
        self.assertEqual(store.get("k"), "value-199")
        self.assertEqual(store.get("keep"), "me")
        self.assertEqual(len(store), 2)
        store.close()

        again = Store(tmp)
        self.assertEqual(len(again), 2)
        self.assertEqual(again.get("k"), "value-199")
        again.close()

    def test_compaction_keeps_expiry(self):
        import time
        tmp = Path(tempfile.mkdtemp(prefix="khazna-test-")) / "data.log"
        store = Store(tmp)
        store.set("short", "v", ttl=0.05)
        store.set("long", "v", ttl=100)
        store.compact()
        time.sleep(0.08)
        self.assertIsNone(store.get("short"))
        self.assertEqual(store.get("long"), "v")
        store.close()


class DurabilityTest(unittest.TestCase):
    def test_fsync_writes_reach_the_file(self):
        tmp = Path(tempfile.mkdtemp(prefix="khazna-test-")) / "data.log"
        store = Store(tmp, fsync=True)
        store.set("k", "v")
        on_disk = tmp.read_bytes()
        self.assertIn(b'"k"', on_disk)
        store.close()

    def test_concurrent_writers_do_not_lose_keys(self):
        store = temp_store()
        def write(prefix: str) -> None:
            for i in range(100):
                store.set("%s-%d" % (prefix, i), str(i))
        threads = [threading.Thread(target=write, args=("t%d" % n,)) for n in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(store), 400)
        store.close()


if __name__ == "__main__":
    unittest.main()
