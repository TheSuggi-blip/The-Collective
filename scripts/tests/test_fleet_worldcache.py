#!/usr/bin/env python3
"""Tests for process-wide single-flight TTL cache & immutable read.db opener (worldcache.py)."""
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "game" / "fleet"))
import worldcache


class TestWorldCache(unittest.TestCase):
    def setUp(self):
        worldcache.clear()

    def test_single_flight_across_20_threads(self):
        calls = []
        barrier = threading.Barrier(20)
        results = []
        lock = threading.Lock()

        def loader():
            calls.append(1)
            time.sleep(0.05)
            return {"ok": True, "n": len(calls)}

        def worker():
            barrier.wait()
            v = worldcache.cached(("sf_test", 1), 10.0, loader)
            with lock:
                results.append(v)

        threads = [threading.Thread(target=worker) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 20)
        self.assertTrue(all(r == {"ok": True, "n": 1} for r in results))

    def test_ro_db_and_sig_invalidation(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "store" / "read.db"
            db.parent.mkdir(parents=True, exist_ok=True)
            con = sqlite3.connect(str(db))
            con.execute("CREATE TABLE t (x INTEGER)")
            con.execute("INSERT INTO t VALUES (42)")
            con.commit()
            con.close()

            sig1 = worldcache.db_sig(td)
            self.assertIsNotNone(sig1)
            ro = worldcache.ro_db(db)
            try:
                self.assertEqual(ro.execute("SELECT x FROM t").fetchone()[0], 42)
            finally:
                ro.close()

            db2 = Path(td) / "store" / "read.db.tmp"
            con2 = sqlite3.connect(str(db2))
            con2.execute("CREATE TABLE t (x INTEGER)")
            con2.execute("INSERT INTO t VALUES (99)")
            con2.execute("INSERT INTO t VALUES (100)")
            con2.commit()
            con2.close()
            time.sleep(0.02)
            db2.replace(db)
            sig2 = worldcache.db_sig(td)
            self.assertNotEqual(sig1, sig2)

    # -- stale-while-revalidate (stale_s) --

    def _slow_reload(self, key, ttl, stale_s, family=None, hold_s=0.6):
        """Fill `key`, let it expire, then start a reload that takes hold_s; returns (thread, release event, result box)."""
        gate = threading.Event()
        box = {}

        def slow():
            gate.wait(hold_s * 5)
            return "new"

        def reloader():
            box["v"] = worldcache.cached(key, ttl, slow, stale_s=stale_s, family=family)

        t = threading.Thread(target=reloader)
        return t, gate, box

    def test_stale_value_is_served_while_another_thread_reloads(self):
        key = ("swr", 1)
        self.assertEqual(worldcache.cached(key, 0.05, lambda: "old", stale_s=5.0), "old")
        time.sleep(0.08)                                   # expired
        t, gate, box = self._slow_reload(key, 0.05, 5.0)
        t.start()
        time.sleep(0.05)                                   # the reloader holds the key's lock now
        t0 = time.monotonic()
        got = worldcache.cached(key, 0.05, lambda: "must-not-run", stale_s=5.0)
        waited = time.monotonic() - t0
        self.assertEqual(got, "old")                       # the last value, at once
        self.assertLess(waited, 0.2)
        gate.set()
        t.join()
        self.assertEqual(box["v"], "new")                  # the reloading thread gets the fresh value
        self.assertEqual(worldcache.cached(key, 5.0, lambda: "must-not-run", stale_s=5.0), "new")

    def test_without_stale_s_a_caller_waits_for_the_reload_as_before(self):
        key = ("swr", 2)
        self.assertEqual(worldcache.cached(key, 0.05, lambda: "old"), "old")
        time.sleep(0.08)
        t, gate, box = self._slow_reload(key, 0.05, 0.0)
        t.start()
        time.sleep(0.05)
        threading.Timer(0.3, gate.set).start()
        t0 = time.monotonic()
        got = worldcache.cached(key, 5.0, lambda: "second-load")
        waited = time.monotonic() - t0
        t.join()
        self.assertGreater(waited, 0.15)                   # it queued behind the reload
        self.assertEqual(got, "new")                       # and took the reloaded value, loading nothing itself

    def test_one_expired_key_is_reloaded_by_one_thread_only(self):
        key = ("swr", 3)
        worldcache.cached(key, 0.05, lambda: "old", stale_s=5.0)
        time.sleep(0.08)
        calls = []
        results = []
        lock = threading.Lock()
        barrier = threading.Barrier(12)

        def loader():
            calls.append(1)
            time.sleep(0.2)
            return "new"

        def worker():
            barrier.wait()
            v = worldcache.cached(key, 5.0, loader, stale_s=5.0)
            with lock:
                results.append(v)

        threads = [threading.Thread(target=worker) for _ in range(12)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(len(calls), 1)
        self.assertEqual(sorted(set(results)), ["new", "old"])
        self.assertEqual(results.count("new"), 1)          # the one that reloaded; the other 11 took the last value

    def test_a_value_older_than_ttl_plus_stale_s_is_not_served(self):
        key = ("swr", 4)
        worldcache.cached(key, 0.05, lambda: "old", stale_s=0.1)
        time.sleep(0.25)                                   # past ttl + stale_s
        t, gate, box = self._slow_reload(key, 0.05, 0.1)
        t.start()
        time.sleep(0.05)
        threading.Timer(0.3, gate.set).start()
        t0 = time.monotonic()
        got = worldcache.cached(key, 5.0, lambda: "second-load", stale_s=0.1)
        waited = time.monotonic() - t0
        t.join()
        self.assertGreater(waited, 0.15)                   # too old to serve: it waited
        self.assertEqual(got, "new")

    def test_family_serves_the_last_copy_while_a_new_key_loads(self):
        fam = ("world", "data")
        self.assertEqual(worldcache.cached(("world", "data", "sig1"), 5.0, lambda: "copy1", stale_s=5.0, family=fam), "copy1")
        new_key = ("world", "data", "sig2")                # a new store copy: a new key, nothing cached under it
        t, gate, box = self._slow_reload(new_key, 5.0, 5.0, family=fam)
        t.start()
        time.sleep(0.05)
        t0 = time.monotonic()
        got = worldcache.cached(new_key, 5.0, lambda: "must-not-run", stale_s=5.0, family=fam)
        waited = time.monotonic() - t0
        self.assertEqual(got, "copy1")
        self.assertLess(waited, 0.2)
        gate.set()
        t.join()
        self.assertEqual(box["v"], "new")
        self.assertEqual(worldcache.cached(new_key, 5.0, lambda: "must-not-run", stale_s=5.0, family=fam), "new")

    def test_a_new_key_without_family_or_first_load_waits(self):
        key = ("swr", 6)
        calls = []

        def loader():
            calls.append(1)
            return "first"

        self.assertEqual(worldcache.cached(key, 5.0, loader, stale_s=5.0, family=("never", "seen")), "first")
        self.assertEqual(len(calls), 1)

    def test_a_failing_reload_leaves_the_last_value_for_the_others(self):
        key = ("swr", 7)
        worldcache.cached(key, 0.05, lambda: "old", stale_s=5.0)
        time.sleep(0.08)

        def boom():
            raise RuntimeError("store unreadable")

        with self.assertRaises(RuntimeError):
            worldcache.cached(key, 0.05, boom, stale_s=5.0)
        self.assertEqual(worldcache.cached(key, 5.0, lambda: "recovered", stale_s=5.0), "recovered")   # the lock was released


if __name__ == "__main__":
    unittest.main()
