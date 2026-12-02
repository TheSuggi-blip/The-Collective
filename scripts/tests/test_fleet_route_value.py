#!/usr/bin/env python3
"""Unit tests for store.py route_hour.goods_value and route_earnings vph_* views."""

import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

FLEET = Path(__file__).resolve().parents[2] / "game" / "fleet"
if str(FLEET) not in sys.path:
    sys.path.insert(0, str(FLEET))

import store         # noqa: E402
import worldcache    # noqa: E402


def _write_market_read_db(data_dir, now_t):
    store_dir = Path(data_dir) / "store"
    store_dir.mkdir(parents=True, exist_ok=True)
    db_path = store_dir / "read.db"
    if db_path.exists():
        db_path.unlink()
    con = sqlite3.connect(str(db_path))
    try:
        con.execute(
            "CREATE TABLE books ("
            "base TEXT, system TEXT, item TEXT, bid REAL, bid_qty INTEGER, "
            "ask REAL, ask_qty INTEGER, t REAL)"
        )
        con.execute("CREATE TABLE items (id TEXT PRIMARY KEY, base_value REAL)")
        con.executemany(
            "INSERT INTO books (base, system, item, bid, bid_qty, ask, ask_qty, t) "
            "VALUES (?,?,?,?,?,?,?,?)",
            [
                ("hub_a", "sys_a", "uranium_ore", 600.0, 500, 650.0, 100, now_t),
                ("hub_b", "sys_b", "uranium_ore", 600.0, 500, 650.0, 100, now_t),
                ("hub_a", "sys_a", "ember_gland", 200.0, 100, 220.0, 50, now_t),
                ("hub_b", "sys_b", "ember_gland", 200.0, 100, 220.0, 50, now_t),
            ],
        )
        con.commit()
    finally:
        con.close()


def _write_runs(data_dir, rows):
    rdir = Path(data_dir) / "routes"
    rdir.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(r, separators=(",", ":")) for r in rows]
    (rdir / "runs.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


class TestFleetRouteValue(unittest.TestCase):
    def setUp(self):
        worldcache.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name) / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        worldcache.clear()
        self.tmp.cleanup()

    def test_vph_equals_cph_without_goods_and_adds_goods_value_when_stored(self):
        now_t = int(time.time())
        t_recent = now_t - 600
        _write_market_read_db(self.data_dir, now_t)
        _write_runs(
            self.data_dir,
            [
                {
                    "route": "test-cash-haul",
                    "kind": "haul",
                    "pilot": "test-hauler-999",
                    "started": store.stamp(t_recent),
                    "minutes": 60.0,
                    "credits_before": 10000,
                    "credits_after": 11200,
                    "delta": 1200,
                    "one_time": 0,
                    "notes": [],
                },
                {
                    "route": "test-mine-uranium",
                    "kind": "mine",
                    "pilot": "test-miner-999",
                    "started": store.stamp(t_recent),
                    "minutes": 60.0,
                    "credits_before": 10000,
                    "credits_after": 9700,
                    "delta": -300,
                    "one_time": 0,
                    "ore": 10,
                    "resource": "uranium_ore",
                    "deposit": "faction",
                    "sold": {},
                    "notes": [],
                },
                {
                    "route": "test-hunt-ember",
                    "kind": "hunt",
                    "pilot": "test-hunter-999",
                    "started": store.stamp(t_recent),
                    "minutes": 30.0,
                    "credits_before": 10000,
                    "credits_after": 9900,
                    "delta": -100,
                    "one_time": 0,
                    "kills": 2,
                    "goods": {"ember_gland": 5, "no_bid_trash": 50},
                    "sold": {},
                    "notes": [],
                },
            ],
        )

        conn = store.open_live(self.data_dir)
        try:
            res = store.take_record(
                conn,
                self.data_dir,
                "routes/runs.jsonl",
                "runs",
                store.take_run,
                store.sum_routes,
                store.HOUR,
                now_t=now_t,
            )
            self.assertEqual(res["added"], 3)

            gv_by_route = dict(
                conn.execute("SELECT route, goods_value FROM route_hour").fetchall()
            )
            self.assertAlmostEqual(gv_by_route["test-cash-haul"], 0.0, places=2)
            # 10 uranium_ore @ 600 * 0.9 = 5400.0
            self.assertAlmostEqual(gv_by_route["test-mine-uranium"], 5400.0, places=2)
            # 5 ember_gland @ 200 * 0.9 = 900.0; no_bid_trash = 0.0
            self.assertAlmostEqual(gv_by_route["test-hunt-ember"], 900.0, places=2)

            rows = {
                r[0]: r[1:]
                for r in conn.execute(
                    "SELECT route, cph_4h, cph_12h, cph_24h, vph_4h, vph_12h, vph_24h "
                    "FROM route_earnings"
                ).fetchall()
            }
            # Cash-only route: vph == cph across all windows
            c4, c12, c24, v4, v12, v24 = rows["test-cash-haul"]
            self.assertEqual((c4, c12, c24), (1200.0, 1200.0, 1200.0))
            self.assertEqual((v4, v12, v24), (c4, c12, c24))

            # Mine route: cash -300/h, goods +5400/h -> vph = 5100/h
            c4, c12, c24, v4, v12, v24 = rows["test-mine-uranium"]
            self.assertEqual((c4, c12, c24), (-300.0, -300.0, -300.0))
            self.assertEqual((v4, v12, v24), (5100.0, 5100.0, 5100.0))

            # Hunt route: cash -100 over 30m (-200/h), goods +900 over 30m (+1800/h) -> vph = 1600/h
            c4, c12, c24, v4, v12, v24 = rows["test-hunt-ember"]
            self.assertEqual((c4, c12, c24), (-200.0, -200.0, -200.0))
            self.assertEqual((v4, v12, v24), (1600.0, 1600.0, 1600.0))
        finally:
            conn.close()

    def test_route_earnings_windows_4h_12h_24h(self):
        now_t = int(time.time())
        _write_market_read_db(self.data_dir, now_t)
        _write_runs(
            self.data_dir,
            [
                {
                    "route": "test-mine-win",
                    "kind": "mine",
                    "pilot": "test-miner-w1",
                    "started": store.stamp(now_t - 600),
                    "minutes": 60.0,
                    "credits_before": 10000,
                    "credits_after": 9800,
                    "delta": -200,
                    "one_time": 0,
                    "ore": 2,
                    "resource": "uranium_ore",
                    "sold": {},
                    "notes": [],
                },
                {
                    "route": "test-mine-win",
                    "kind": "mine",
                    "pilot": "test-miner-w2",
                    "started": store.stamp(now_t - 8 * 3600),
                    "minutes": 60.0,
                    "credits_before": 10000,
                    "credits_after": 9800,
                    "delta": -200,
                    "one_time": 0,
                    "ore": 10,
                    "resource": "uranium_ore",
                    "sold": {},
                    "notes": [],
                },
                {
                    "route": "test-mine-win",
                    "kind": "mine",
                    "pilot": "test-miner-w3",
                    "started": store.stamp(now_t - 16 * 3600),
                    "minutes": 60.0,
                    "credits_before": 10000,
                    "credits_after": 9800,
                    "delta": -200,
                    "one_time": 0,
                    "ore": 20,
                    "resource": "uranium_ore",
                    "sold": {},
                    "notes": [],
                },
            ],
        )
        conn = store.open_live(self.data_dir)
        try:
            store.take_record(
                conn,
                self.data_dir,
                "routes/runs.jsonl",
                "runs",
                store.take_run,
                store.sum_routes,
                store.HOUR,
                now_t=now_t,
            )
            row = conn.execute(
                "SELECT cph_4h, cph_12h, cph_24h, vph_4h, vph_12h, vph_24h "
                "FROM route_earnings WHERE route = 'test-mine-win'"
            ).fetchone()
            # 4h:  (-200 + 1080) / 1h = 880
            # 12h: (-400 + 6480) / 2h = 3040
            # 24h: (-600 + 17280) / 3h = 5560
            self.assertEqual(row, (-200.0, -200.0, -200.0, 880.0, 3040.0, 5560.0))
        finally:
            conn.close()

    def test_existing_live_db_migration_and_recount(self):
        now_t = int(time.time())
        t_recent = now_t - 600
        hour = t_recent - t_recent % store.HOUR
        _write_market_read_db(self.data_dir, now_t)

        # Build a pre-migration live.db lacking route_hour.goods_value
        live_path = self.data_dir / "store" / "live.db"
        raw_row = {
            "route": "test-legacy-mine",
            "kind": "mine",
            "pilot": "test-miner-old",
            "started": store.stamp(t_recent),
            "minutes": 60.0,
            "credits_before": 10000,
            "credits_after": 9750,
            "delta": -250,
            "one_time": 0,
            "ore": 5,
            "resource": "uranium_ore",
            "sold": {},
            "notes": [],
        }
        pre = sqlite3.connect(str(live_path))
        try:
            pre.executescript(
                "CREATE TABLE meta (key TEXT PRIMARY KEY, value);"
                "CREATE TABLE runs (pilot TEXT NOT NULL, route TEXT NOT NULL, kind TEXT, "
                "started TEXT NOT NULL, t INTEGER NOT NULL, minutes REAL, credits REAL, "
                "one_time REAL, readable INTEGER, row TEXT, PRIMARY KEY (pilot, route, started));"
                "CREATE TABLE route_hour (route TEXT NOT NULL, hour INTEGER NOT NULL, "
                "runs INTEGER, minutes REAL, read_minutes REAL, credits REAL, one_time REAL, "
                "PRIMARY KEY (route, hour));"
            )
            pre.execute("INSERT INTO meta VALUES ('earned.rule', '3')")
            pre.execute(
                "INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    raw_row["pilot"],
                    raw_row["route"],
                    raw_row["kind"],
                    raw_row["started"],
                    t_recent,
                    60.0,
                    -250.0,
                    0.0,
                    1,
                    json.dumps(raw_row, separators=(",", ":")),
                ),
            )
            pre.execute(
                "INSERT INTO route_hour VALUES (?,?,?,?,?,?,?)",
                ("test-legacy-mine", hour, 1, 60.0, 60.0, -250.0, 0.0),
            )
            pre.commit()
        finally:
            pre.close()

        conn = store.open_live(self.data_dir)
        try:
            rh_cols = {r[1] for r in conn.execute("PRAGMA table_info(route_hour)").fetchall()}
            self.assertIn("goods_value", rh_cols)
            re_cols = [r[1] for r in conn.execute("PRAGMA table_info(route_earnings)").fetchall()]
            for col in (
                "route", "kind", "grp", "last_hour", "hours_since",
                "runs_4h", "cph_4h", "runs_12h", "cph_12h", "runs_24h", "cph_24h",
                "runs_all", "cph_all", "paid_once", "vph_4h", "vph_12h", "vph_24h",
            ):
                self.assertIn(col, re_cols)

            # Before recount: NULL goods_value coalesces to 0 so vph == cph
            pre_row = conn.execute(
                "SELECT cph_4h, vph_4h FROM route_earnings WHERE route = 'test-legacy-mine'"
            ).fetchone()
            self.assertEqual(pre_row, (-250.0, -250.0))

            moved = store.recount(conn, data=self.data_dir, now_t=now_t)
            self.assertGreaterEqual(moved, 1)

            gv = conn.execute(
                "SELECT goods_value FROM route_hour WHERE route = 'test-legacy-mine'"
            ).fetchone()[0]
            self.assertAlmostEqual(gv, 5 * 600.0 * 0.9, places=2)

            post_row = conn.execute(
                "SELECT cph_4h, vph_4h, vph_12h, vph_24h FROM route_earnings "
                "WHERE route = 'test-legacy-mine'"
            ).fetchone()
            self.assertEqual(post_row, (-250.0, 2450.0, 2450.0, 2450.0))

            desc = store.DESCRIPTIONS["route_earnings"]
            self.assertIn("vph_4h", desc)
            self.assertIn("vph_12h", desc)
            self.assertIn("vph_24h", desc)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
