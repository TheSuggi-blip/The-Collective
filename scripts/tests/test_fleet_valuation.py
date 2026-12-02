#!/usr/bin/env python3
"""Unit tests for game/fleet/valuation.py and hunt_net.py / hive.py guarded valuations."""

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

import hive          # noqa: E402
import hunt_net      # noqa: E402
import valuation     # noqa: E402
import worldcache    # noqa: E402


def _make_read_db(
    data_dir,
    books=(),
    items=(),
    holdings=(),
    faction_storage=(),
    missions=(),
    include_hunt_tables=False,
):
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
        if books:
            con.executemany(
                "INSERT INTO books (base, system, item, bid, bid_qty, ask, ask_qty, t) "
                "VALUES (?,?,?,?,?,?,?,?)",
                books,
            )
        if items:
            con.executemany("INSERT INTO items (id, base_value) VALUES (?,?)", items)
        if include_hunt_tables:
            con.execute("CREATE TABLE lanes (a TEXT, b TEXT)")
            con.execute("CREATE TABLE systems (id TEXT, empire TEXT, stronghold INTEGER)")
            con.execute("CREATE TABLE stations (name TEXT, system TEXT, tag TEXT)")
            con.execute("CREATE TABLE bases (base TEXT, system TEXT, poi TEXT, kind TEXT)")
            con.execute("CREATE TABLE places (system TEXT, poi TEXT, base TEXT, name TEXT)")
            con.execute(
                "CREATE TABLE herds (system TEXT, poi TEXT, creature TEXT, name TEXT, "
                "role TEXT, count INTEGER, t REAL)"
            )
            con.execute("CREATE TABLE observations (kind TEXT, subject TEXT, t REAL)")
            con.execute("CREATE TABLE holdings (item TEXT, units INTEGER)")
            con.execute("CREATE TABLE faction_storage (base TEXT, item TEXT, units INTEGER)")
            con.execute("CREATE TABLE missions (kind TEXT, reward REAL, objectives TEXT)")
            if holdings:
                con.executemany("INSERT INTO holdings (item, units) VALUES (?,?)", holdings)
            if faction_storage:
                con.executemany(
                    "INSERT INTO faction_storage (base, item, units) VALUES (?,?,?)",
                    faction_storage,
                )
            if missions:
                con.executemany(
                    "INSERT INTO missions (kind, reward, objectives) VALUES (?,?,?)",
                    missions,
                )
        con.commit()
    finally:
        con.close()
    return db_path


def _write_bursar_buys(data_dir, entries, now_t):
    fdir = Path(data_dir) / "fleet"
    fdir.mkdir(parents=True, exist_ok=True)
    doc = {"updated_at": int(now_t), "entries": entries}
    (fdir / "bursar_buys.json").write_text(json.dumps(doc), encoding="ascii")


class TestFleetValuation(unittest.TestCase):
    def setUp(self):
        worldcache.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / "data"
        self.repo_dir = self.root / "repo"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.repo_dir.mkdir(parents=True, exist_ok=True)
        self.now_t = 1764680000.0

    def tearDown(self):
        worldcache.clear()
        self.tmp.cleanup()

    def test_spoofed_single_station_bid_not_used(self):
        _make_read_db(
            self.data_dir,
            books=[
                ("hub_a", "sys_a", "silver_ore", 100.0, 500, 120.0, 100, self.now_t),
                ("hub_b", "sys_b", "silver_ore", 100.0, 500, 120.0, 100, self.now_t),
                ("spoof_hub", "sys_c", "silver_ore", 5000.0, 5, 0.0, 0, self.now_t),
            ],
        )
        vals = valuation.unit_values(self.data_dir, ["silver_ore"], now_t=self.now_t)
        rec = vals["silver_ore"]
        self.assertEqual(rec["method"], "guarded")
        self.assertAlmostEqual(rec["fair"], 100.0, places=2)
        self.assertAlmostEqual(rec["bid"], 100.0, places=2)
        self.assertAlmostEqual(rec["unit"], 90.0, places=2)
        self.assertLess(rec["unit"], 150.0)
        self.assertEqual(
            valuation.best_bid_stations(self.data_dir, now_t=self.now_t).get("silver_ore"),
            "hub_a",
        )

    def test_own_buy_orders_excluded(self):
        _make_read_db(
            self.data_dir,
            books=[
                ("hub_own", "sys_a", "uranium_ore", 800.0, 200, 0.0, 0, self.now_t),
                ("hub_mix", "sys_b", "uranium_ore", 500.0, 300, 0.0, 0, self.now_t),
                ("hub_ext", "sys_c", "uranium_ore", 500.0, 300, 0.0, 0, self.now_t),
                ("hub_own", "sys_a", "self_bid_only", 400.0, 50, 0.0, 0, self.now_t),
            ],
        )
        _write_bursar_buys(
            self.data_dir,
            {
                "MCV Trader1": {
                    "hub_own": {
                        "at": int(self.now_t),
                        "items": {"uranium_ore": 200, "self_bid_only": 50},
                    },
                    "hub_mix": {
                        "at": int(self.now_t),
                        "items": {"uranium_ore": 100},
                    },
                }
            },
            self.now_t,
        )
        vals = valuation.unit_values(
            self.data_dir, ["uranium_ore", "self_bid_only"], now_t=self.now_t
        )
        u_rec = vals["uranium_ore"]
        self.assertEqual(u_rec["method"], "guarded")
        self.assertAlmostEqual(u_rec["fair"], 500.0, places=2)
        self.assertAlmostEqual(u_rec["bid"], 500.0, places=2)
        self.assertAlmostEqual(u_rec["unit"], 450.0, places=2)
        self.assertEqual(u_rec["depth"], 500)

        s_rec = vals["self_bid_only"]
        self.assertEqual(s_rec["method"], "no-bid")
        self.assertEqual(s_rec["unit"], 0.0)
        self.assertEqual(s_rec["depth"], 0)
        self.assertEqual(
            valuation.goods_value(self.data_dir, {"self_bid_only": 25}, now_t=self.now_t),
            0.0,
        )

    def test_units_beyond_depth_worth_zero(self):
        _make_read_db(
            self.data_dir,
            books=[
                ("hub_a", "sys_a", "cobalt_ore", 200.0, 20, 0.0, 0, self.now_t),
                ("hub_b", "sys_b", "cobalt_ore", 100.0, 30, 0.0, 0, self.now_t),
                ("hub_c", "sys_c", "cobalt_ore", 200.0, 40, 0.0, 0, self.now_t),
            ],
        )
        vals = valuation.unit_values(self.data_dir, ["cobalt_ore"], now_t=self.now_t)
        self.assertEqual(vals["cobalt_ore"]["depth"], 90)
        self.assertAlmostEqual(vals["cobalt_ore"]["unit"], 180.0, places=2)

        v_50 = valuation.goods_value(self.data_dir, {"cobalt_ore": 50}, now_t=self.now_t)
        v_90 = valuation.goods_value(self.data_dir, {"cobalt_ore": 90}, now_t=self.now_t)
        v_500 = valuation.goods_value(self.data_dir, {"cobalt_ore": 500}, now_t=self.now_t)
        self.assertAlmostEqual(v_50, 50 * 200.0 * 0.9, places=2)
        self.assertAlmostEqual(v_90, 60 * 200.0 * 0.9 + 30 * 100.0 * 0.9, places=2)
        self.assertAlmostEqual(v_500, v_90, places=2)

    def test_no_bid_and_stale_books_worth_zero(self):
        stale_t = self.now_t - 7.0 * 3600.0
        _make_read_db(
            self.data_dir,
            books=[
                ("hub_old1", "sys_a", "stale_ore", 300.0, 500, 0.0, 0, stale_t),
                ("hub_old2", "sys_b", "stale_ore", 300.0, 500, 0.0, 0, stale_t),
            ],
        )
        vals = valuation.unit_values(
            self.data_dir, ["never_bid_item", "stale_ore"], now_t=self.now_t
        )
        for iid in ("never_bid_item", "stale_ore"):
            self.assertEqual(vals[iid]["method"], "no-bid")
            self.assertEqual(vals[iid]["unit"], 0.0)
            self.assertEqual(vals[iid]["bid"], 0.0)
            self.assertEqual(vals[iid]["depth"], 0)
        self.assertEqual(
            valuation.goods_value(
                self.data_dir, {"never_bid_item": 100, "stale_ore": 100}, now_t=self.now_t
            ),
            0.0,
        )

    def test_unanchored_haircut_and_fail_closed(self):
        # Single tiny bid (qty < 5, cash < 1000) is excluded from fair_map (fair == 0).
        # With catalog base_value it gets guarded bid x 0.5 ("unanchored"); without it fails closed ("no-bid").
        _make_read_db(
            self.data_dir,
            books=[
                ("hub_a", "sys_a", "tiny_cat", 10.0, 2, 0.0, 0, self.now_t),
                ("hub_a", "sys_a", "tiny_nocat", 10.0, 2, 0.0, 0, self.now_t),
            ],
            items=[("tiny_cat", 20.0)],
        )
        vals = valuation.unit_values(
            self.data_dir, ["tiny_cat", "tiny_nocat"], now_t=self.now_t
        )
        c_rec = vals["tiny_cat"]
        self.assertEqual(c_rec["method"], "unanchored")
        self.assertEqual(c_rec["fair"], 0.0)
        self.assertAlmostEqual(c_rec["bid"], 10.0, places=2)
        self.assertAlmostEqual(c_rec["unit"], 5.0, places=2)
        self.assertEqual(c_rec["depth"], 2)
        self.assertAlmostEqual(
            valuation.goods_value(self.data_dir, {"tiny_cat": 10}, now_t=self.now_t),
            10.0,
            places=2,
        )

        n_rec = vals["tiny_nocat"]
        self.assertEqual(n_rec["method"], "no-bid")
        self.assertEqual(n_rec["unit"], 0.0)
        self.assertEqual(n_rec["depth"], 0)

    def test_hunt_loot_does_not_use_mission_reward_as_per_unit_price(self):
        # hollow_pilgrim drops (ember_gland, caustic_sac); mirror_skate drops (foil_scale,).
        # A 61,000 cr delivery mission for 10 ember_gland (6,100 cr/u raw) must be capped at fair x 1.5
        # and only apply while held stock < mission units; an unbid drop's 100,000 cr mission adds 0.
        _make_read_db(
            self.data_dir,
            books=[
                ("hub_a", "sys_a", "ember_gland", 100.0, 500, 120.0, 100, self.now_t),
                ("hub_b", "sys_b", "ember_gland", 100.0, 500, 120.0, 100, self.now_t),
            ],
            missions=[
                ("delivery", 61000.0, "Deliver 10 ember_gland to hub_a"),
                ("delivery", 100000.0, "Deliver 20 foil_scale to hub_a"),
            ],
            include_hunt_tables=True,
        )
        world = hunt_net.load_combat_world(
            self.data_dir, self.repo_dir, hunt_net.DEFAULT_POLICY, now_t=self.now_t
        )
        hp_val = world["species_loot_val"]["hollow_pilgrim"]
        self.assertLessEqual(hp_val, 150.0)
        self.assertAlmostEqual(hp_val, 150.0, places=1)
        self.assertEqual(world["species_loot_val"]["mirror_skate"], 0.0)

        # Once we already hold all 10 units the mission asks for, the mission bonus drops to 0.
        _make_read_db(
            self.data_dir,
            books=[
                ("hub_a", "sys_a", "ember_gland", 100.0, 500, 120.0, 100, self.now_t),
                ("hub_b", "sys_b", "ember_gland", 100.0, 500, 120.0, 100, self.now_t),
            ],
            holdings=[("ember_gland", 10)],
            missions=[
                ("delivery", 61000.0, "Deliver 10 ember_gland to hub_a"),
            ],
            include_hunt_tables=True,
        )
        world2 = hunt_net.load_combat_world(
            self.data_dir, self.repo_dir, hunt_net.DEFAULT_POLICY, now_t=self.now_t
        )
        self.assertLessEqual(world2["species_loot_val"]["hollow_pilgrim"], 90.0)
        self.assertLess(world2["species_loot_val"]["hollow_pilgrim"], hp_val)

if __name__ == "__main__":
    unittest.main()
