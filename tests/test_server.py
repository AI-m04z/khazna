import socket
import tempfile
import unittest
from pathlib import Path

from khazna import crash_test
from khazna.client import Client
from khazna.server import Server
from khazna.store import Store


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = Store(Path(cls.tmp.name) / "data.log")
        cls.server = Server(("127.0.0.1", 0), cls.store).start_background()
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls.tmp.cleanup()

    def client(self) -> Client:
        return Client("127.0.0.1", self.port)

    def test_ping(self):
        with self.client() as client:
            self.assertEqual(client.command("PING"), "PONG")

    def test_set_get_roundtrip(self):
        with self.client() as client:
            client.set("k1", "hello world")
            self.assertEqual(client.get("k1"), "hello world")

    def test_get_missing_returns_nil(self):
        with self.client() as client:
            self.assertEqual(client.command("GET nothere"), "NIL")

    def test_delete(self):
        with self.client() as client:
            client.set("k2", "v")
            self.assertTrue(client.delete("k2"))
            self.assertFalse(client.delete("k2"))

    def test_ttl(self):
        with self.client() as client:
            client.set("k3", "v", ttl=60)
            self.assertGreater(int(client.command("TTL k3")), 50)
            client.set("k4", "v")
            self.assertEqual(client.command("TTL k4"), "-1")
            self.assertEqual(client.command("TTL nope"), "-2")

    def test_keys_and_stats(self):
        with self.client() as client:
            client.set("a", "1")
            client.set("b", "2")
            keys = client.command("KEYS").split(",")
            self.assertIn("a", keys)
            self.assertIn("b", keys)
            stats = client.command("STATS")
            self.assertIn('"keys"', stats)

    def test_compact_command(self):
        with self.client() as client:
            client.set("c", "v")
            self.assertIn("live_records", client.command("COMPACT"))

    def test_unknown_command_is_an_error_not_a_crash(self):
        with self.client() as client:
            with self.assertRaises(ValueError):
                client.command("FLY")
            self.assertEqual(client.command("PING"), "PONG")

    def test_usage_errors(self):
        with self.client() as client:
            with self.assertRaises(ValueError):
                client.command("SET onlykey")
            with self.assertRaises(ValueError):
                client.command("GET")

    def test_bad_ttl_is_rejected(self):
        with self.client() as client:
            with self.assertRaises(ValueError):
                client.command("SET k v EX soon")

    def test_empty_command(self):
        with self.client() as client:
            with self.assertRaises(ValueError):
                client.command("")

    def test_quit_closes_cleanly(self):
        client = self.client()
        self.assertEqual(client.command("QUIT"), "BYE")
        client._reader.close()
        client._sock.close()

    def test_many_sequential_clients(self):
        for i in range(20):
            with self.client() as client:
                client.set("seq%d" % i, str(i))
                self.assertEqual(client.get("seq%d" % i), str(i))


class CrashTest(unittest.TestCase):
    """The real thing: SIGKILL a server process mid-load and check the data."""

    def test_acknowledged_writes_survive_sigkill(self):
        result = crash_test.run(ops=300, port=6393)
        self.assertEqual(result["verdict"], "PASS")
        self.assertEqual(result["missing"], 0)
        self.assertEqual(result["corrupt"], 0)
        self.assertEqual(result["keys_after_restart"], 300)

    def test_torn_tail_is_dropped(self):
        result = crash_test.torn_tail_demo(port=6394)
        self.assertEqual(result["verdict"], "PASS")
        self.assertEqual(result["keys_after_recovery"], 100)
        self.assertGreater(result["torn_bytes_dropped"], 0)


if __name__ == "__main__":
    unittest.main()
