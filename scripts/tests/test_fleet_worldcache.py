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

    def test_a_value_older_than_ttl_plus_stale_s_still_serves_while_a_reload_is_in_flight(self):
        key = ("swr", 5)
        worldcache.cached(key, 0.05, lambda: "old", stale_s=0.1)
        time.sleep(0.25)                                   # past ttl + stale_s, within STALE_MAX_S
        t, gate, box = self._slow_reload(key, 0.05, 0.1)
        t.start()                                          # the caller that found the lock free reloads
        time.sleep(0.05)
        t0 = time.monotonic()
        got = worldcache.cached(key, 5.0, lambda: "must-not-run", stale_s=0.1)
        self.assertEqual(got, "old")                       # the others do not queue behind it
        self.assertLess(time.monotonic() - t0, 0.2)
        gate.set()
        t.join()
        self.assertEqual(box["v"], "new")

    def test_a_value_older_than_stale_max_is_not_served(self):
        key = ("swr", 4)
        worldcache.cached(key, 0.05, lambda: "old", stale_s=0.1)
        self.addCleanup(setattr, worldcache, "STALE_MAX_S", worldcache.STALE_MAX_S)
        worldcache.STALE_MAX_S = 0.15
        time.sleep(0.25)                                   # past ttl + max(stale_s, STALE_MAX_S)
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

    # -- eviction, the lock table, one reload per family (2026-12-02) --

    def test_many_small_keys_never_evict_a_fresh_world(self):
        # the haulers' per-run hop walks made hundreds of keys; at 256 the cache used to clear itself whole
        fam = ("hunt_world", "data")
        calls = []
        world = lambda: calls.append(1) or {"herds": 1}
        worldcache.cached(("hunt_world", "data", "sig1"), 60.0, world, stale_s=5.0, family=fam)
        for i in range(3 * worldcache._MAX_ENTRIES):
            worldcache.cached(("haul_bfs_from", 1, 2, "sys%d" % i), 60.0, lambda: {"a": 1})
        self.assertLessEqual(len(worldcache._CACHE), worldcache._MAX_ENTRIES)
        worldcache.cached(("hunt_world", "data", "sig1"), 60.0, world, stale_s=5.0, family=fam)
        self.assertEqual(len(calls), 1)                    # still a hit: no reload

    def test_the_lock_table_never_drops_a_lock_a_loader_holds(self):
        key = ("slow_world", 1)
        calls, started, gate = [], threading.Event(), threading.Event()

        def slow():
            calls.append(1)
            started.set()
            gate.wait(5)
            return "w"

        t = threading.Thread(target=lambda: worldcache.cached(key, 60.0, slow))
        t.start()
        started.wait(5)
        for i in range(3 * worldcache._MAX_ENTRIES):      # the lock table overflows and is pruned meanwhile
            worldcache.cached(("small", i), 0.01, lambda: 1)
        box = {}
        t2 = threading.Thread(target=lambda: box.setdefault("v", worldcache.cached(key, 60.0, slow)))
        t2.start()
        time.sleep(0.1)
        gate.set()
        t.join()
        t2.join()
        self.assertEqual(len(calls), 1)                    # the second caller waited on the same lock
        self.assertEqual(box["v"], "w")

    def test_one_reload_per_family_whatever_key_starts_it(self):
        fam = ("mine_world", "data")
        worldcache.cached(("mine_world", "data", "sig1"), 0.05, lambda: "copy1", stale_s=5.0, family=fam)
        time.sleep(0.08)
        t, gate, box = self._slow_reload(("mine_world", "data", "sig2"), 5.0, 5.0, family=fam)
        t.start()
        time.sleep(0.05)
        calls = []
        got = worldcache.cached(("mine_world", "data", "sig3"), 5.0, lambda: calls.append(1) or "copy3", stale_s=5.0, family=fam)
        self.assertEqual((got, calls), ("copy1", []))      # a newer store copy did not start a second reload
        gate.set()
        t.join()
        self.assertEqual(box["v"], "new")

    def test_who_waited_for_a_world_takes_what_was_loaded_meanwhile(self):
        """2026-12-02: with no copy to serve (a worker's first load, a store copy older than STALE_MAX_S) every caller
        waits for the family's lock, each with the key of the store copy it saw; a load under one key drops the
        family's other key, so each waiter loaded the world again, one after the other."""
        fam = ("haul_books", "data")
        gate, calls, got = threading.Event(), [], []

        def first():
            calls.append("sig1")
            gate.wait(5)
            return "books"

        def ask(sig, loader):
            got.append(worldcache.cached(("haul_books", "data", sig), 60.0, loader, stale_s=5.0, family=fam))
        loading = threading.Thread(target=ask, args=("sig1", first))
        loading.start()
        time.sleep(0.05)
        waiters = [threading.Thread(target=ask, args=(sig, lambda sig=sig: calls.append(sig) or "books again"))
                   for sig in ("sig2", "sig3", "sig2", "sig4")]
        for w in waiters:
            w.start()
        time.sleep(0.1)
        gate.set()
        for th in [loading] + waiters:
            th.join(5)
        self.assertEqual(calls, ["sig1"])                  # one load freed every waiter
        self.assertEqual(got, ["books"] * 5)

    def test_who_waited_loads_itself_when_the_reload_before_it_failed(self):
        fam = ("haul_books", "data")
        gate, got = threading.Event(), []

        def failing():
            gate.wait(5)
            raise OSError("the store copy went away")

        def first():
            try:
                worldcache.cached(("haul_books", "data", "sig1"), 60.0, failing, stale_s=5.0, family=fam)
            except OSError:
                got.append("failed")
        loading = threading.Thread(target=first)
        loading.start()
        time.sleep(0.05)
        waiter = threading.Thread(target=lambda: got.append(worldcache.cached(("haul_books", "data", "sig2"), 60.0, lambda: "books", stale_s=5.0, family=fam)))
        waiter.start()
        time.sleep(0.05)
        gate.set()
        loading.join(5)
        waiter.join(5)
        self.assertEqual(got, ["failed", "books"])

    def test_a_family_keeps_one_copy_in_memory(self):
        fam = ("haul_books", "data")
        for sig in ("sig1", "sig2", "sig3"):
            worldcache.cached(("haul_books", "data", sig), 60.0, lambda: [sig] * 3, stale_s=5.0, family=fam)
        self.assertEqual([k for k in worldcache._CACHE if k[0] == "haul_books"], [("haul_books", "data", "sig3")])

    def test_stats_count_loads_and_stale_values_served(self):
        fam = ("fit_world", "data")
        worldcache.cached(("fit_world", "data", 1), 0.05, lambda: "a", stale_s=5.0, family=fam)
        time.sleep(0.08)
        t, gate, box = self._slow_reload(("fit_world", "data", 1), 0.05, 5.0, family=fam)
        t.start()
        time.sleep(0.05)
        worldcache.cached(("fit_world", "data", 1), 0.05, lambda: "b", stale_s=5.0, family=fam)
        gate.set()
        t.join()
        loads, seconds, stale = worldcache.stats()["fit_world"]
        self.assertEqual((loads, stale), (2, 1))
        self.assertGreaterEqual(seconds, 0.0)


if __name__ == "__main__":
    unittest.main()
