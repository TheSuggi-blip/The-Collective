#!/usr/bin/env python3
import importlib.util
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "game" / "fleet"))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bursar = _load("bursar_test_mod", ROOT / "game" / "fleet" / "bursar.py")


class BursarEngineTests(unittest.TestCase):
    def _make_world(self, tmp):
        root = Path(tmp)
        data = root / "data"
        (data / "store").mkdir(parents=True, exist_ok=True)
        (data / "fleet" / "orders").mkdir(parents=True, exist_ok=True)
        (root / "game" / "routes").mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(data / "store" / "read.db"))
        con.executescript("""
            CREATE TABLE places (system TEXT, poi TEXT, kind TEXT, name TEXT, base TEXT, t INT);
            CREATE TABLE systems (id TEXT, name TEXT, empire TEXT);
            CREATE TABLE books (base TEXT, system TEXT, item TEXT, bid REAL, bid_qty REAL, ask REAL, ask_qty REAL, t INT);
            INSERT INTO systems VALUES ('sys_a', 'Alpha', 'voidborn');
            INSERT INTO systems VALUES ('sys_b', 'Beta', 'voidborn');
            INSERT INTO systems VALUES ('sys_c', 'Wild', '');
            INSERT INTO places VALUES ('sys_a', 'p_a', 'station', 'Base A', 'base_a', 100);
            INSERT INTO places VALUES ('sys_b', 'p_b', 'station', 'Base B', 'base_b', 100);
            INSERT INTO places VALUES ('sys_c', 'p_c', 'station', 'Wild Base', 'base_c', 100);
            INSERT INTO books VALUES ('base_a', 'sys_a', 'iron_ore', 10, 5000, 15, 5000, 100);
            INSERT INTO books VALUES ('base_b', 'sys_b', 'gold_ore', 50, 2000, 70, 2000, 100);
            INSERT INTO books VALUES ('base_c', 'sys_c', 'gold_ore', 90, 9000, 100, 9000, 100);
        """)
        con.close()
        return root, data

    def test_atomic_station_claim_enforces_one_per_station_and_policed_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, data = self._make_world(tmp)
            now_t = time.time()
            pol = dict(bursar.DEFAULT_POLICY, max_per_station=1, policed_only=True)
            c1 = bursar.claim_station(data, root, "trader-1", {"empire": "voidborn", "base": "base_a"}, pol, now_t=now_t)
            self.assertIsNotNone(c1)
            self.assertEqual(c1["base"], "base_a")
            c2 = bursar.claim_station(data, root, "trader-2", {"empire": "voidborn"}, pol, now_t=now_t)
            self.assertIsNotNone(c2)
            self.assertEqual(c2["base"], "base_b")
            c3 = bursar.claim_station(data, root, "trader-3", {"empire": "voidborn"}, pol, now_t=now_t)
            self.assertIsNone(c3)
            bursar.release_claim(data, "trader-1")
            c4 = bursar.claim_station(data, root, "trader-3", {"empire": "voidborn"}, pol, now_t=now_t)
            self.assertEqual(c4["base"], "base_a")

    def test_plan_bursar_actions_respects_reserves_hits_strong_bids_and_places_buy_walls(self):
        book = {
            "foil_scale": {"best_buy": 40, "best_buy_qty": 20, "best_sell": 80, "best_sell_qty": 100},
            "junk_rock": {"best_buy": 90, "best_buy_qty": 10, "best_sell": 110, "best_sell_qty": 50},
            "surplus_widget": {"best_buy": 20, "best_buy_qty": 5, "best_sell": 120, "best_sell_qty": 50},
        }
        stored = {"foil_scale": 50, "junk_rock": 8, "surplus_widget": 12}
        open_needs = {"foil_scale": 100}
        reserved = {"foil_scale"}
        catalog_vals = {"foil_scale": 50, "junk_rock": 100, "surplus_widget": 100}
        acts = bursar.plan_bursar_actions(book, stored, [], open_needs, reserved, catalog_vals, 80000, bursar.DEFAULT_POLICY)
        self.assertFalse(any(a[0].startswith("sell_") and a[1] == "foil_scale" for a in acts))
        buys = [a for a in acts if a[0] == "buy_create" and a[1] == "foil_scale"]
        self.assertEqual(len(buys), 1)
        self.assertEqual(buys[0][3], 41)
        self.assertIn(("sell_bid", "junk_rock", 8, 90), acts)
        self.assertIn(("sell_create", "surplus_widget", 12, 119), acts)


    def test_bursar_never_outbids_or_undercuts_its_own_standing_orders(self):
        book = {
            "foil_scale": {"best_buy": 41, "best_buy_qty": 200, "best_sell": 80, "best_sell_qty": 100},
            "surplus_widget": {"best_buy": 20, "best_buy_qty": 5, "best_sell": 119, "best_sell_qty": 12},
        }
        own_orders = [
            {"order_id": "b1", "item_id": "foil_scale", "side": "buy", "remaining": 200, "price_each": 41},
            {"order_id": "s1", "item_id": "surplus_widget", "side": "sell", "remaining": 12, "price_each": 119},
        ]
        # The 12 listed units are escrowed out of storage (Markets & Orders): storage holds 0 of them.
        acts = bursar.plan_bursar_actions(
            book, {}, own_orders, {"foil_scale": 200}, {"foil_scale"},
            {"foil_scale": 50, "surplus_widget": 100}, 80000, bursar.DEFAULT_POLICY,
        )
        # Already best bid (41) and best ask (119) -> zero modify/create calls!
        self.assertEqual(acts, [])



    def test_uncapped_escrow_uses_full_free_cash_above_min_keep(self):
        book = {"outpost_kit": {"best_buy": 150000, "best_buy_qty": 1, "best_sell": 220000, "best_sell_qty": 1}}
        pol = json.loads(json.dumps(bursar.DEFAULT_POLICY))
        pol["min_cash_keep"] = 20000
        pol["buy"]["max_escrow_per_station"] = 0
        acts = bursar.plan_bursar_actions(book, {}, [], {"outpost_kit": 1}, set(), {"outpost_kit": 180000}, 200000, pol)
        buys = [a for a in acts if a[0] == "buy_create" and a[1] == "outpost_kit"]
        self.assertEqual(len(buys), 1)
        self.assertEqual(buys[0][2], 1)
        self.assertEqual(buys[0][3], 150001)

    def test_buy_lane_off_unwinds_own_buy_orders_and_keeps_sells(self):
        book = {"cobalt_ink": {"best_buy": 143, "best_buy_qty": 200, "best_sell": 170, "best_sell_qty": 50}}
        own_orders = [
            {"order_id": "b1", "item_id": "cobalt_ink", "side": "buy", "remaining": 200, "price_each": 143},
            {"order_id": "b2", "item_id": "silicon_ore", "side": "buy", "remaining": 0, "price_each": 6},
            {"order_id": "s1", "item_id": "surplus_widget", "side": "sell", "remaining": 12, "price_each": 119},
        ]
        pol = json.loads(json.dumps(bursar.DEFAULT_POLICY))
        pol["buy"]["enabled"] = False
        acts = bursar.plan_bursar_actions(book, {}, own_orders, {"cobalt_ink": 276}, {"cobalt_ink"}, {}, 80000, pol)
        self.assertEqual([a for a in acts if a[0].startswith("buy_")], [("buy_cancel", "cobalt_ink", "b1")])
        pol["buy"]["unwind_when_off"] = False
        acts = bursar.plan_bursar_actions(book, {}, own_orders, {"cobalt_ink": 276}, {"cobalt_ink"}, {}, 80000, pol)
        self.assertEqual([a for a in acts if a[0].startswith("buy_")], [])

    def test_order_stations_read_from_the_view_orders_hint(self):
        hint = ("You must be docked or provide a station_id to view your orders.\n\n2 buy orders and 2 sell orders on the "
                "market at crimson_war_citadel, node_beta_industrial_station (32,961 credits and 301 items in escrow)")
        self.assertEqual(bursar.order_stations(hint), (2, ["crimson_war_citadel", "node_beta_industrial_station"]))
        self.assertEqual(bursar.order_stations("0 buy orders and 3 sell orders on the market at base_a (0 credits and 7 items in escrow)"),
                         (0, ["base_a"]))
        self.assertEqual(bursar.order_stations("No personal orders."), (0, []))

    def test_unwind_base_wins_the_claim_without_taking_another_pilots_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, data = self._make_world(tmp)
            now_t = time.time()
            pol = dict(bursar.DEFAULT_POLICY, max_per_station=1, policed_only=True)
            c1 = bursar.claim_station(data, root, "trader-1", {"empire": "voidborn", "docked": "base_a"}, pol, now_t=now_t)
            self.assertEqual(c1["base"], "base_a")
            c2 = bursar.claim_station(data, root, "trader-2", {"empire": "voidborn", "docked": "base_b"}, pol,
                                      now_t=now_t, unwind_bases={"base_a"})
            self.assertEqual(c2["base"], "base_a")
            self.assertTrue(c2.get("unwind"))
            claims = json.loads((data / "fleet" / "bursar_claims.json").read_text())
            self.assertEqual(claims["base_a"]["pilot"], "trader-1")
            self.assertNotIn("base_b", claims)
            # a lawless unwind base stays out while policed_only holds
            c3 = bursar.claim_station(data, root, "trader-3", {"empire": "voidborn"}, pol, now_t=now_t, unwind_bases={"base_c"})
            self.assertEqual(c3["base"], "base_b")
            self.assertFalse(c3.get("unwind"))


    def test_fleet_wide_buy_cap_prevents_duplication(self):
        book = {"cobalt_ink": {"best_buy": 100, "best_buy_qty": 20, "best_sell": 160, "best_sell_qty": 50}}
        pol = json.loads(json.dumps(bursar.DEFAULT_POLICY))
        pol["buy"]["enabled"] = True
        pol["buy"]["max_escrow_per_station"] = 0
        pol["buy"]["max_units_per_order"] = 200
        with tempfile.TemporaryDirectory() as tmp:
            bursar.sync_fleet_buys(tmp, "trader-1", "base_a", [{"item_id": "cobalt_ink", "side": "buy", "remaining": 200}])
            other2 = bursar.sync_fleet_buys(tmp, "trader-2", "base_b", [])
            self.assertEqual(other2.get("cobalt_ink"), 200)
            acts2 = bursar.plan_bursar_actions(book, {}, [], {"cobalt_ink": 276}, set(), {"cobalt_ink": 100}, 200000, pol, fleet_open_buys=other2)
            self.assertEqual([(a[0], a[1], a[2]) for a in acts2 if a[0] == "buy_create"], [("buy_create", "cobalt_ink", 76)])
            bursar.sync_fleet_buys(tmp, "trader-2", "base_b", [{"item_id": "cobalt_ink", "side": "buy", "remaining": 76}])
            other3 = bursar.sync_fleet_buys(tmp, "trader-3", "base_c", [])
            acts3 = bursar.plan_bursar_actions(book, {}, [], {"cobalt_ink": 276}, set(), {"cobalt_ink": 100}, 200000, pol, fleet_open_buys=other3)
            self.assertEqual([a for a in acts3 if a[0] == "buy_create"], [])
            acts4 = bursar.plan_bursar_actions(book, {}, [{"order_id": "old1", "item_id": "closed_item", "side": "buy", "remaining": 50, "price_each": 50}], {"cobalt_ink": 276}, set(), {}, 200000, pol, fleet_open_buys=other3)
            self.assertIn(("buy_cancel", "closed_item", "old1"), acts4)
            # Legacy duplicate buy order (other_q=200, listed=200, need=276 -> allowed=76) cancels and defers repost to next poll
            self.assertTrue(bursar._is_excess_buy(200, 276, 200, 200))
            self.assertFalse(bursar._is_excess_buy(76, 276, 200, 200))
            self.assertFalse(bursar._is_excess_buy(200, 276, 0, 200))
            acts5 = bursar.plan_bursar_actions(
                book, {}, [{"order_id": "dup1", "item_id": "cobalt_ink", "side": "buy", "remaining": 200, "price_each": 100}],
                {"cobalt_ink": 276}, set(), {"cobalt_ink": 100}, 200000, pol, fleet_open_buys={"cobalt_ink": 200},
            )
            self.assertIn(("buy_cancel", "cobalt_ink", "dup1"), acts5)
            self.assertEqual([a for a in acts5 if a[0] == "buy_create" and a[1] == "cobalt_ink"], [])



    def test_sync_fleet_buys_detects_fills_and_skips_cancelled(self):
        """sync_fleet_buys books escrow fill on non-cancelled unit drop and ignores cancelled oids."""
        import tempfile, json
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            (data / "fleet").mkdir(parents=True, exist_ok=True)
            # Initial open orders: o1 (100 @ 50), o2 (50 @ 100)
            bursar.sync_fleet_buys(str(data), "trader-1", "hub_a", [
                {"order_id": "o1", "side": "buy", "item_id": "iron_ore", "remaining": 100, "price_each": 50},
                {"order_id": "o2", "side": "buy", "item_id": "gold_ore", "remaining": 50, "price_each": 100},
            ], book_fills=True)
            # o1 partially fills 40 units (rem=60); o2 is cancelled (in skip_fill_oids)
            bursar.sync_fleet_buys(str(data), "trader-1", "hub_a", [
                {"order_id": "o1", "side": "buy", "item_id": "iron_ore", "remaining": 60, "price_each": 50},
            ], skip_fill_oids={"o2"}, book_fills=True)
            ot = json.loads((data / "fleet" / "onetime.json").read_text(encoding="utf-8"))
            self.assertEqual(len(ot), 1)
            self.assertEqual(ot[0][1], "trader-1")
            self.assertEqual(ot[0][2], "Exchange buy escrow: filled")
            self.assertEqual(ot[0][3], 2000)
    def test_priority_empty_neutral_kept_while_random_empty_neutral_skipped(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "store" / "read.db"
            db.parent.mkdir(parents=True, exist_ok=True)
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE systems (id TEXT, empire TEXT, stronghold INTEGER)")
            con.execute("CREATE TABLE places (system TEXT, poi TEXT, base TEXT, name TEXT)")
            con.execute("CREATE TABLE books (base TEXT, item TEXT, bid REAL, bid_qty INTEGER, ask REAL, ask_qty INTEGER, t REAL)")
            con.executemany("INSERT INTO systems VALUES (?,?,?)", [
                ("ridgecrest", "", 0), ("ghost_sys", "", 0), ("arneb", "", 0),
            ])
            con.executemany("INSERT INTO places VALUES (?,?,?,?)", [
                ("ridgecrest", "rc_poi", "rc_base", "Collective Resort Ridgecrest"),
                ("ghost_sys", "gh_poi", "gh_base", "Empty Ghost Base"),
                ("arneb", "ar_poi", "ar_base", "The Obsidian Well"),
            ])
            con.execute("INSERT INTO books VALUES ('ar_base','silver_ore',101,1000,0,0,1000)")
            con.commit()
            con.close()
            sts = bursar.load_exchange_stations(
                td, policed_only=False, include_empty_neutral=False, priority_bases={"rc_base"}
            )
            bases = {s["base"] for s in sts}
            self.assertIn("rc_base", bases)
            self.assertIn("ar_base", bases)
            self.assertNotIn("gh_base", bases)




class TestBursarTreasuryFloor(unittest.TestCase):
    def test_buy_treasury_floor_gate(self):
        book = {"titanium_ore": {"best_buy": 40, "best_buy_qty": 100, "best_sell": 60, "best_sell_qty": 100}}
        pol = {
            "min_cash_keep": 20000,
            "sell": {"enabled": False},
            "buy": {
                "enabled": True,
                "min_treasury_cr": 500000,
                "max_escrow_per_station": 100000,
                "max_orders_per_station": 4,
                "max_units_per_order": 100,
                "max_unit_price_ratio": 0.90,
                "outbid_cr": 1,
                "use_needs_tsv": True,
                "extra_items": [],
            },
        }
        acts_low = bursar.plan_bursar_actions(
            book, {}, [], {"titanium_ore": 100}, set(), {"titanium_ore": 40}, 80000, pol, treasury_cr=97000
        )
        self.assertFalse(any(a[0].startswith("buy_") for a in acts_low))
        acts_ok = bursar.plan_bursar_actions(
            book, {}, [], {"titanium_ore": 100}, set(), {"titanium_ore": 40}, 80000, pol, treasury_cr=600000
        )
        self.assertTrue(any(a[0] == "buy_create" for a in acts_ok))

    def test_unwind_excess_runs_below_treasury_floor(self):
        book = {"nebula_stellar_vintage": {"best_buy": 400, "best_buy_qty": 200, "best_sell": 500, "best_sell_qty": 100}}
        own = [{"order_id": "ord-1", "item_id": "nebula_stellar_vintage", "side": "buy", "remaining": 200, "price_each": 400}]
        pol = {
            "min_cash_keep": 20000,
            "sell": {"enabled": False},
            "buy": {
                "enabled": True,
                "unwind_excess": True,
                "min_treasury_cr": 500000,
                "max_escrow_per_station": 50000,
                "max_orders_per_station": 4,
                "max_units_per_order": 60,
                "use_needs_tsv": True,
                "extra_items": [],
            },
        }
        acts = bursar.plan_bursar_actions(
            book, {}, own, {}, set(), {"nebula_stellar_vintage": 400}, 50000, pol, treasury_cr=97000
        )
        self.assertEqual(acts, [("buy_cancel", "nebula_stellar_vintage", "ord-1")])




class TestBursarItemSizes(unittest.TestCase):
    def test_faction_pull_respects_item_size(self):
        picks = bursar._select_faction_surplus_to_pull(
            {"lead_ore": 1000},
            {"lead_ore": {"best_buy": 120, "best_buy_qty": 1000, "best_sell": 130}},
            set(),
            540,
            max_kinds=4,
            catalog_vals={"lead_ore": 120},
            item_sizes={"lead_ore": 2},
        )
        self.assertEqual(picks, [("lead_ore", 270)])



class TestRidgecrestCriticalInfraAndPublicWalls(unittest.TestCase):
    def test_flex_polymer_resort_buy_ask_is_deduplicated_and_buys_only_at_the_resort(self):
        book = {"flex_polymer": {"best_buy": 60, "best_buy_qty": 100, "best_sell": 80, "best_sell_qty": 200}}
        pol = {
            "min_cash_keep": 20000,
            "sell": {"enabled": False},
            "buy": {"enabled": False, "min_treasury_cr": 500000},
            "resort_restock": {
                "enabled": True,
                "base": "a2cee88abdcb31db229c04315f0ef6e1",
                "min_treasury_cr": 120000,
                "max_spend_per_pass_cr": 12000,
                "max_unit_price_cr": 450,
                "max_fair_mult": 1.35,
                "target_stock_per_item": 24,
                "priority_items": ["flex_polymer"],
            },
        }
        rc = "a2cee88abdcb31db229c04315f0ef6e1"
        # 1. Away from the resort and from every lockbox hub: no restock buy at all (goods would strand there).
        acts = bursar.plan_bursar_actions(
            book, {}, [], {}, set(), {"flex_polymer": 80}, 50000, pol,
            fleet_open_buys={}, treasury_cr=600000,
            resort_shortfalls=[("flex_polymer", 24)], base_id="confederacy_central_command",
        )
        self.assertFalse(any(a[0] in ("resort_buy_ask", "buy_create") for a in acts), acts)
        # 2. At the resort, the fleet already bids for 200: the critical item is de-duplicated too.
        acts = bursar.plan_bursar_actions(
            book, {}, [], {}, set(), {"flex_polymer": 80}, 50000, pol,
            fleet_open_buys={"flex_polymer": 200}, treasury_cr=600000,
            resort_shortfalls=[("flex_polymer", 24)], base_id=rc,
        )
        self.assertFalse(any(a[0] in ("resort_buy_ask", "buy_create") for a in acts), acts)
        # 3. At the resort with no open buys anywhere: buys the shortfall from the ask.
        acts = bursar.plan_bursar_actions(
            book, {}, [], {}, set(), {"flex_polymer": 80}, 50000, pol,
            fleet_open_buys={}, treasury_cr=600000,
            resort_shortfalls=[("flex_polymer", 24)], base_id=rc,
        )
        self.assertIn(("resort_buy_ask", "flex_polymer", 24, 80), acts)
        # 4. At a lockbox hub the haulers collect from: allowed.
        acts = bursar.plan_bursar_actions(
            book, {}, [], {}, set(), {"flex_polymer": 80}, 50000, pol,
            fleet_open_buys={}, treasury_cr=600000, resort_shortfalls=[("flex_polymer", 24)],
            base_id="node_beta_industrial_station", restock_buy_bases={"node_beta_industrial_station"},
        )
        self.assertIn(("resort_buy_ask", "flex_polymer", 24, 80), acts)

    def test_ridgecrest_public_buy_walls_only_fire_at_ridgecrest(self):
        book = {"iron_ore": {"best_buy": 10, "best_buy_qty": 50, "best_sell": 20, "best_sell_qty": 50}}
        pol = {
            "min_cash_keep": 20000,
            "sell": {"enabled": False},
            "buy": {"enabled": False},
            "ridgecrest_public_buy_walls": {
                "enabled": True,
                "base": "a2cee88abdcb31db229c04315f0ef6e1",
                "min_treasury_cr": 500000,
                "max_escrow_cr": 20000,
                "max_units_per_item": 100,
                "price_ratio": 0.95,
                "items": ["iron_ore"],
            },
        }
        acts_other = bursar.plan_bursar_actions(
            book, {}, [], {}, set(), {"iron_ore": 15}, 50000, pol,
            treasury_cr=600000, base_id="central_nexus",
        )
        self.assertEqual(acts_other, [])
        acts_rc = bursar.plan_bursar_actions(
            book, {}, [], {}, set(), {"iron_ore": 15}, 50000, pol,
            treasury_cr=600000, base_id="a2cee88abdcb31db229c04315f0ef6e1",
        )
        self.assertTrue(any(a[0] == "buy_create" and a[1] == "iron_ore" and a[2] == 100 for a in acts_rc), acts_rc)
        pol["ridgecrest_public_buy_walls"]["max_stock_per_item"] = 500
        acts_full = bursar.plan_bursar_actions(
            book, {"iron_ore": 600}, [], {}, set(), {"iron_ore": 15}, 50000, pol,
            treasury_cr=600000, base_id="a2cee88abdcb31db229c04315f0ef6e1",
        )
        self.assertEqual(acts_full, [])



    def test_mm_spread_places_guarded_order_skews_on_inventory_and_pulls_at_qmax(self):
        mm_cfg = {
            "enabled": True, "min_treasury_cr": 0, "max_escrow_per_station": 12000,
            "max_orders_per_station": 3, "max_units_per_order": 20, "max_inv_per_item": 20,
            "max_item_value_cr": 8000, "min_stations": 3, "min_fair_price": 15,
            "min_spread_pct": 0.40, "min_ask_qty": 5, "max_ask_qty": 5000,
            "gap_fill_ratio": 0.45, "max_bid_fair_ratio": 0.60, "max_bid_ask_ratio": 0.60,
            "max_ask_fair_mult": 2.0, "toxicity_ask_floor_ratio": 0.80,
            "inv_skew_max_pct": 0.25, "outbid_cr": 1,
        }
        pol = {"min_cash_keep": 30000, "sell": {"enabled": False}, "buy": {"enabled": False}, "mm_spread": mm_cfg}
        book = {"power_cell": {"best_buy": 0, "best_buy_qty": 0, "best_sell": 440, "best_sell_qty": 25}}
        fmap = {"power_cell": {"fair_price": 450.0, "spoof_risk": "LOW", "stations": 6}}
        # 1. Zero inventory: gap-fill bid at ~45% of min(450,440) = 198 cr, capped by max_item_value_cr
        acts0 = bursar.plan_bursar_actions(book, {}, [], {}, set(), {"power_cell": 450}, 50000, pol, fair_price_map=fmap)
        mm0 = [a for a in acts0 if a[0] == "mm_buy_create" and a[1] == "power_cell"]
        self.assertEqual(len(mm0), 1, acts0)
        p0 = mm0[0][3]
        self.assertGreaterEqual(p0, 180)
        self.assertLessEqual(p0, int(440 * 0.60))
        # 2. Half inventory (10 / 20 units): Avellaneda-Stoikov skew lowers bid strictly below p0!
        acts_half = bursar.plan_bursar_actions(book, {"power_cell": 10}, [], {}, set(), {"power_cell": 450}, 50000, pol, fair_price_map=fmap)
        mm_h = [a for a in acts_half if a[0] == "mm_buy_create" and a[1] == "power_cell"]
        self.assertEqual(len(mm_h), 1, acts_half)
        self.assertLess(mm_h[0][3], p0)
        # 3. Full inventory (20 / 20 units = Q_max): hard pull cancels existing MM buy order and places zero new bids!
        open_ord = [{"order_id": "mm-ord-1", "item_id": "power_cell", "side": "buy", "remaining": 5, "price_each": p0}]
        acts_full = bursar.plan_bursar_actions(book, {"power_cell": 20}, open_ord, {}, set(), {"power_cell": 450}, 50000, pol, fair_price_map=fmap)
        self.assertTrue(any(a == ("buy_cancel", "power_cell", "mm-ord-1") for a in acts_full), acts_full)
        self.assertFalse(any(a[0] == "mm_buy_create" for a in acts_full), acts_full)

    def test_mm_spread_rejects_spoof_ask_quote_stuffing_glut_and_pulls_on_falling_knife(self):
        mm_cfg = {
            "enabled": True, "min_treasury_cr": 0, "max_escrow_per_station": 12000,
            "max_orders_per_station": 3, "max_units_per_order": 20, "max_inv_per_item": 25,
            "max_item_value_cr": 4000, "min_stations": 3, "min_fair_price": 15,
            "min_spread_pct": 0.40, "min_ask_qty": 5, "max_ask_qty": 5000,
            "gap_fill_ratio": 0.45, "max_bid_fair_ratio": 0.60, "max_bid_ask_ratio": 0.60,
            "max_ask_fair_mult": 2.0, "toxicity_ask_floor_ratio": 0.80,
            "inv_skew_max_pct": 0.25, "outbid_cr": 1,
        }
        pol = {"min_cash_keep": 30000, "sell": {"enabled": False}, "buy": {"enabled": True, "unwind_excess": True}, "mm_spread": mm_cfg}
        book = {
            "spoof_ask_item": {"best_buy": 20, "best_buy_qty": 10, "best_sell": 5000, "best_sell_qty": 10},
            "stuffed_bid_item": {"best_buy": 400, "best_buy_qty": 50, "best_sell": 550, "best_sell_qty": 20},
            "glut_item": {"best_buy": 0, "best_buy_qty": 0, "best_sell": 539, "best_sell_qty": 217191},
            "thin_hub_item": {"best_buy": 0, "best_buy_qty": 0, "best_sell": 500, "best_sell_qty": 10},
            "falling_knife": {"best_buy": 100, "best_buy_qty": 10, "best_sell": 350, "best_sell_qty": 20},
        }
        fmap = {
            "spoof_ask_item": {"fair_price": 100.0, "spoof_risk": "LOW", "stations": 6},
            "stuffed_bid_item": {"fair_price": 500.0, "spoof_risk": "LOW", "stations": 6},
            "glut_item": {"fair_price": 600.0, "spoof_risk": "LOW", "stations": 6},
            "thin_hub_item": {"fair_price": 500.0, "spoof_risk": "SINGLE_HUB", "stations": 1},
            "falling_knife": {"fair_price": 500.0, "spoof_risk": "LOW", "stations": 6},
        }
        open_knife = [{"order_id": "fk-1", "item_id": "falling_knife", "side": "buy", "remaining": 5, "price_each": 225}]
        acts = bursar.plan_bursar_actions(book, {}, open_knife, {}, set(), {}, 50000, pol, fair_price_map=fmap)
        self.assertFalse(any(a[0] == "mm_buy_create" for a in acts), acts)
        self.assertTrue(any(a == ("buy_cancel", "falling_knife", "fk-1") for a in acts), acts)

    def test_resort_restock_honors_explicit_zero_min_treasury_cr(self):
        pol = {
            "min_cash_keep": 20000,
            "sell": {"enabled": False},
            "buy": {"enabled": False},
            "resort_restock": {
                "enabled": True, "base": "a2cee88abdcb31db229c04315f0ef6e1",
                "min_treasury_cr": 0, "max_spend_per_pass_cr": 10000,
                "max_unit_price_cr": 500, "max_fair_mult": 1.35,
            },
        }
        book = {"coolant": {"best_buy": 80, "best_buy_qty": 5, "best_sell": 100, "best_sell_qty": 20}}
        acts = bursar.plan_bursar_actions(
            book, {}, [], {}, set(), {"coolant": 100}, 45000, pol,
            treasury_cr=10000, resort_shortfalls=[("coolant", 10)], base_id="a2cee88abdcb31db229c04315f0ef6e1",
        )
        self.assertTrue(any(a[0] == "resort_buy_ask" and a[1] == "coolant" for a in acts), acts)



    def test_startup_unwind_skips_when_mm_spread_active_and_protects_rbw_resort(self):
        # 1. With buy.enabled + mm_spread.enabled, startup unwind must return empty set
        # so mm_spread/Ridgecrest orders never bypass max_per_station=1 and stack Bursars.
        pol = json.loads(json.dumps(bursar.DEFAULT_POLICY))
        pol["buy"]["enabled"] = True
        pol["buy"]["unwind_excess"] = True
        pol["mm_spread"] = {"enabled": True}
        st_buys = {
            "a2cee88abdcb31db229c04315f0ef6e1": [
                {"item_id": "nitro_cold_brew", "remaining": 24, "price_each": 2},
                {"item_id": "weapon_core", "remaining": 10, "price_each": 250},
            ]
        }
        self.assertEqual(bursar.compute_startup_unwind_bases(pol, {}, st_buys, {}), set())

        # 2. With mm_spread disabled, Ridgecrest buy-walls & resort_restock priority items stay protected,
        # while a genuinely unrequested non-protected item still triggers unwind.
        pol["mm_spread"] = {"enabled": False}
        pol["ridgecrest_public_buy_walls"] = {
            "enabled": True,
            "base": "a2cee88abdcb31db229c04315f0ef6e1",
            "items": ["nitro_cold_brew"],
        }
        pol["resort_restock"] = {"enabled": True, "priority_items": ["power_cell"]}
        st_prot = {
            "a2cee88abdcb31db229c04315f0ef6e1": [
                {"item_id": "nitro_cold_brew", "remaining": 24},
                {"item_id": "power_cell", "remaining": 5},
            ]
        }
        self.assertEqual(bursar.compute_startup_unwind_bases(pol, {}, st_prot, {}), set())
        st_excess = {
            "other_base": [{"item_id": "random_junk", "remaining": 20}]
        }
        self.assertEqual(bursar.compute_startup_unwind_bases(pol, {}, st_excess, {}), {"other_base"})

    def test_refresh_claim_updates_timestamp_without_disturbing_other_stations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, data = BursarEngineTests()._make_world(tmp)
            t0 = 1795900000.0
            pol = dict(bursar.DEFAULT_POLICY, max_per_station=1, policed_only=True)
            c1 = bursar.claim_station(data, root, "trader-1", {"empire": "voidborn", "docked": "base_a"}, pol, now_t=t0)
            self.assertEqual(c1["base"], "base_a")
            ok = bursar.refresh_claim(data, "trader-1", "base_a", now_t=t0 + 600.0)
            self.assertTrue(ok)
            claims = json.loads((data / "fleet" / "bursar_claims.json").read_text())
            self.assertEqual(claims["base_a"]["claimed_at"], int(t0 + 600))
            self.assertEqual(claims["base_a"]["holders"]["trader-1"], int(t0 + 600))


class TestDeskTenureFuelAndBackoff(unittest.TestCase):
    """Package 3: desks keep their station, never fly without fuel, and back off instead of retrying."""

    def setUp(self):
        self._orig_stock = bursar._stock_values
        self.stock = ({}, {})
        bursar._stock_values = lambda data: self.stock

    def tearDown(self):
        bursar._stock_values = self._orig_stock

    def _world(self, tmp):
        return BursarEngineTests()._make_world(tmp)

    def _pol(self):
        return dict(json.loads(json.dumps(bursar.DEFAULT_POLICY)), max_per_station=1, policed_only=False)

    def test_docked_desk_with_work_stays_put(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, data = self._world(tmp)
            now_t = time.time()
            (data / "fleet" / "bursar_sells.json").write_text(json.dumps({"entries": {"trader-1": {"base_b": {
                "at": int(now_t), "items": {"gold_ore": 5}, "orders": {}}}}}))
            # base_c scores higher on depth, and own stock elsewhere is large: a desk with open orders still stays.
            self.stock = ({"trader-1": {"base_a": 90000.0}}, {})
            diag = {}
            c = bursar.claim_station(data, root, "trader-1", {"empire": "voidborn", "docked": "base_b", "system": "sys_b"},
                                     self._pol(), now_t=now_t, diag=diag)
            self.assertEqual(c["base"], "base_b")
            self.assertEqual(c.get("stay"), "open sell orders")
            # No work and no unserved stock anywhere: stays as well (no musical chairs).
            self.stock = ({}, {})
            (data / "fleet" / "bursar_sells.json").write_text(json.dumps({"entries": {}}))
            c = bursar.claim_station(data, root, "trader-1", {"empire": "voidborn", "docked": "base_b", "system": "sys_b"},
                                     self._pol(), now_t=now_t)
            self.assertEqual(c["base"], "base_b")
            self.assertEqual(c.get("stay"), "no unserved stock in reach")

    def test_idle_desk_relocates_only_toward_unserved_stock_by_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, data = self._world(tmp)
            now_t = time.time()
            self.stock = ({"trader-1": {"base_a": 30000.0, "base_c": 60000.0}}, {})
            c = bursar.claim_station(data, root, "trader-1", {"empire": "voidborn", "docked": "base_b", "system": "sys_b"},
                                     self._pol(), now_t=now_t)
            self.assertEqual(c["base"], "base_c")
            self.assertTrue(c.get("relocate"))
            # The richest station already has a desk: the next one by value is taken.
            bursar.release_claim(data, "trader-1")
            bursar.claim_station(data, root, "trader-9", {"empire": "voidborn", "docked": "base_c"}, self._pol(), now_t=now_t)
            c = bursar.claim_station(data, root, "trader-1", {"empire": "voidborn", "docked": "base_b", "system": "sys_b"},
                                     self._pol(), now_t=now_t)
            self.assertEqual(c["base"], "base_a")
            # Stock under relocate_min_stock_cr never pulls a desk away.
            bursar.release_claim(data, "trader-1")
            self.stock = ({"trader-1": {"base_a": 900.0}}, {})
            c = bursar.claim_station(data, root, "trader-1", {"empire": "voidborn", "docked": "base_b", "system": "sys_b"},
                                     self._pol(), now_t=now_t)
            self.assertEqual(c["base"], "base_b")

    def test_no_relocation_when_fuel_does_not_cover_the_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, data = self._world(tmp)
            now_t = time.time()
            diag = {}
            # In space with 2 fuel: even a 0-jump station needs the dock reserve plus one reserve jump (9).
            c = bursar.claim_station(data, root, "trader-1", {"empire": "voidborn", "system": "sys_a", "fuel": 2, "max_fuel": 110},
                                     self._pol(), now_t=now_t, diag=diag)
            self.assertIsNone(c)
            self.assertGreater(diag.get("fuel_skipped", 0), 0)
            self.assertEqual(diag.get("fuel"), 2.0)
            claims = json.loads((data / "fleet" / "bursar_claims.json").read_text())
            self.assertFalse(any("trader-1" in json.dumps(v) for v in claims.values()))
            c = bursar.claim_station(data, root, "trader-1", {"empire": "voidborn", "system": "sys_a", "fuel": 110, "max_fuel": 110},
                                     self._pol(), now_t=now_t)
            self.assertIsNotNone(c)
            # Docked at its own station with an empty tank: staying costs no fuel and is allowed.
            bursar.release_claim(data, "trader-1")
            c = bursar.claim_station(data, root, "trader-1", {"empire": "voidborn", "docked": "base_b", "system": "sys_b", "fuel": 0, "max_fuel": 110},
                                     self._pol(), now_t=now_t)
            self.assertEqual(c["base"], "base_b")

    def test_backoff_doubles_caps_and_clears(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            pol = {"backoff": {"base_s": 300, "max_s": 1000}}
            t0 = 1796000000.0
            r1 = bursar._backoff_set(data, "trader-1", "unreachable", pol, now_t=t0)
            self.assertEqual(r1["until"] - t0, 300)
            r2 = bursar._backoff_set(data, "trader-1", "unreachable", pol, now_t=t0 + 310)
            self.assertEqual(r2["until"] - (t0 + 310), 600)
            r3 = bursar._backoff_set(data, "trader-1", "unreachable", pol, now_t=t0 + 920)
            self.assertEqual(r3["until"] - (t0 + 920), 1000)
            self.assertIsNotNone(bursar._backoff_get(data, "trader-1", now_t=t0 + 930))
            self.assertIsNone(bursar._backoff_get(data, "trader-1", now_t=t0 + 2000))
            bursar._backoff_clear(data, "trader-1")
            self.assertIsNone(bursar._backoff_get(data, "trader-1", now_t=t0 + 930))
            # base_s 0 turns back-off off (0 is a valid value, not a default)
            self.assertIsNone(bursar._backoff_set(data, "trader-2", "x", {"backoff": {"base_s": 0}}, now_t=t0))

    def test_parked_claim_holds_the_station_between_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, data = self._world(tmp)
            t0 = time.time()
            c1 = bursar.claim_station(data, root, "trader-1", {"empire": "voidborn", "docked": "base_b"}, self._pol(), now_t=t0)
            self.assertEqual(c1["base"], "base_b")
            self.assertTrue(bursar.park_claim(data, "trader-1", "base_b", ttl_s=600, now_t=t0))
            # 2 minutes later (no order file, past the 90 s grace) another desk does not take the parked station.
            c2 = bursar.claim_station(data, root, "trader-2", {"empire": "voidborn"}, self._pol(), now_t=t0 + 120)
            self.assertNotEqual(c2["base"], "base_b")
            bursar.release_claim(data, "trader-2")
            # The owner's next run takes it back.
            c3 = bursar.claim_station(data, root, "trader-1", {"empire": "voidborn", "docked": "base_b"}, self._pol(), now_t=t0 + 130)
            self.assertEqual(c3["base"], "base_b")
            claims = json.loads((data / "fleet" / "bursar_claims.json").read_text())
            self.assertNotIn("parked", claims["base_b"])
            # Parked and never back: the station frees after park_ttl_s.
            bursar.park_claim(data, "trader-1", "base_b", ttl_s=600, now_t=t0 + 200)
            c4 = bursar.claim_station(data, root, "trader-2", {"empire": "voidborn", "docked": "base_b"}, self._pol(), now_t=t0 + 900)
            self.assertEqual(c4["base"], "base_b")


class TestSellLifeCycle(unittest.TestCase):
    """Package 3: first_seen is written and kept; stale asks step down slowly and never under the floor."""

    def _pol(self):
        pol = json.loads(json.dumps(bursar.DEFAULT_POLICY))
        pol["buy"]["enabled"] = False
        pol["sell"].update({"stale_step_minutes": 45, "stale_step_pct": 0.04, "stale_step_jitter": 0.2,
                            "reprice_above_fair_mult": 1.5, "min_price_ratio": 0.65})
        return pol

    def test_sync_fleet_sells_writes_and_keeps_first_seen(self):
        with tempfile.TemporaryDirectory() as tmp:
            t0 = 1796000000
            o = {"order_id": "o1", "side": "sell", "item_id": "widget", "remaining": 10, "price_each": 100}
            bursar.sync_fleet_sells(tmp, "trader-1", "base_a", [o], now_t=t0)
            led = lambda: json.loads((Path(tmp) / "fleet" / "bursar_sells.json").read_text())["entries"]["trader-1"]["base_a"]["orders"]["o1"]
            self.assertEqual((led()["first_seen"], led()["priced_at"]), (t0, t0))
            bursar.sync_fleet_sells(tmp, "trader-1", "base_a", [o], now_t=t0 + 600)
            self.assertEqual((led()["first_seen"], led()["priced_at"]), (t0, t0))
            bursar.sync_fleet_sells(tmp, "trader-1", "base_a", [dict(o, price_each=96)], now_t=t0 + 1200)
            self.assertEqual((led()["first_seen"], led()["priced_at"]), (t0, t0 + 1200))
            bursar.sync_fleet_sells(tmp, "trader-1", "base_a", [dict(o, price_each=96, remaining=7)], now_t=t0 + 1800)
            self.assertEqual(led()["filled_at"], t0 + 1800)
            self.assertEqual(led()["first_seen"], t0)
            # A long ledger TTL keeps the record of an unvisited station; the 6 h default drops it.
            bursar.sync_fleet_sells(tmp, "trader-1", "base_b", [], now_t=t0 + 8 * 3600, ttl_s=172800)
            self.assertIn("base_a", json.loads((Path(tmp) / "fleet" / "bursar_sells.json").read_text())["entries"]["trader-1"])

    def _plan(self, own_price, age_s, stored=None, fair=100.0, bid=50, risk="LOW", pol=None):
        now_t = 1796000000.0
        book = {"widget": {"best_buy": bid, "best_buy_qty": 20, "best_sell": own_price, "best_sell_qty": 10}}
        own = [{"order_id": "s1", "item_id": "widget", "side": "sell", "remaining": 10, "price_each": own_price}]
        meta = {"s1": {"first_seen": int(now_t - age_s), "priced_at": int(now_t - age_s)}}
        fmap = {"widget": {"fair_price": fair, "twap": fair, "spoof_risk": risk, "stations": 6}}
        return bursar.plan_bursar_actions(book, stored or {}, own, {}, set(), {"widget": fair}, 80000, pol or self._pol(),
                                          now_t=now_t, fair_price_map=fmap, order_meta=meta)

    def test_stale_ask_steps_down_slowly_and_never_below_the_floor(self):
        # Fresh quote (10 min): untouched, even though it is fully listed (storage 0).
        self.assertEqual(self._plan(140, 600), [])
        # Stale (70 min > 45 min x 1.2): one 4% step.
        self.assertEqual(self._plan(140, 4200), [("sell_modify", "widget", "s1", 134)])
        # Near the floor (0.72 x fair = 72): the step stops at the floor.
        self.assertEqual(self._plan(73, 4200), [("sell_modify", "widget", "s1", 72)])
        # At the floor: nothing more.
        self.assertEqual(self._plan(72, 99999), [])
        # Staging switch: manage_listed=false restores the old reach (fully listed items are not revisited).
        pol = self._pol()
        pol["sell"]["manage_listed"] = False
        self.assertEqual(self._plan(140, 4200, pol=pol), [])

    def test_overpriced_listing_reprices_to_the_guard_ask(self):
        acts = self._plan(400, 4200)
        self.assertEqual(acts, [("sell_modify", "widget", "s1", 150)])
        # A thin/spoofable fair value never drives the big cut: the slow step applies instead.
        acts = self._plan(400, 4200, risk="THIN")
        self.assertEqual(acts, [("sell_modify", "widget", "s1", 384)])

    def test_thin_rival_ask_does_not_drag_a_standing_listing_down(self):
        now_t = 1796000000.0
        own = [{"order_id": "s1", "item_id": "widget", "side": "sell", "remaining": 40, "price_each": 140}]
        meta = {"s1": {"first_seen": int(now_t - 600), "priced_at": int(now_t - 600)}}
        fmap = {"widget": {"fair_price": 100.0, "twap": 100.0, "spoof_risk": "LOW", "stations": 6}}
        def plan(ask_q):
            book = {"widget": {"best_buy": 50, "best_buy_qty": 20, "best_sell": 90, "best_sell_qty": ask_q}}
            return bursar.plan_bursar_actions(book, {}, own, {}, set(), {"widget": 100.0}, 80000, self._pol(),
                                              now_t=now_t, fair_price_map=fmap, order_meta=meta)
        # 1 unit at 90 under our 40 @ 140: ignored (fresh quote stays).
        self.assertEqual(plan(1), [])
        # 50 units at 90: a real ask, undercut by 1 (above the 72 floor).
        self.assertEqual(plan(50), [("sell_modify", "widget", "s1", 89)])

    def test_collapsed_fair_floor_blocks_penny_dumps(self):
        pol = self._pol()
        book = {"relic": {"best_buy": 3, "best_buy_qty": 1000, "best_sell": 0, "best_sell_qty": 0}}
        fmap = {"relic": {"fair_price": 2.0, "twap": 2.0, "spoof_risk": "LOW", "stations": 5}}
        acts = bursar.plan_bursar_actions(book, {"relic": 50}, [], {}, set(), {"relic": 2.0}, 80000, pol,
                                          fair_price_map=fmap, catalog_base_values={"relic": 200})
        self.assertEqual(acts, [("sell_create", "relic", 50, 100)])
        # Without the catalog value the old behaviour stands (dump into the bid).
        acts = bursar.plan_bursar_actions(book, {"relic": 50}, [], {}, set(), {"relic": 2.0}, 80000, pol, fair_price_map=fmap)
        self.assertTrue(all(a[3] < 10 for a in acts if a[0] in ("sell_bid", "sell_create")), acts)

    def test_new_stock_is_listed_beside_escrowed_listings(self):
        acts = self._plan(140, 600, stored={"widget": 12})
        self.assertEqual(acts, [("sell_create", "widget", 12, 140)])
        pol = self._pol()
        pol["sell"]["storage_holds_listed"] = True
        self.assertEqual(self._plan(140, 600, stored={"widget": 12}, pol=pol), [("sell_create", "widget", 2, 140)])


class TestRestockFailClosedAndFleetWide(unittest.TestCase):
    def _pol(self):
        return {"min_cash_keep": 20000, "sell": {"enabled": False}, "buy": {"enabled": False},
                "resort_restock": {"enabled": True, "base": "a2cee88abdcb31db229c04315f0ef6e1", "min_treasury_cr": 0,
                                   "max_spend_per_pass_cr": 20000, "max_unit_price_cr": 1200, "max_fair_mult": 1.35,
                                   "target_stock_per_item": 16, "priority_items": ["power_cell"]}}

    def test_restock_fails_closed_without_a_guard_ceiling(self):
        # No fair value anywhere and a one-sided ask: safe_buy_ceiling is 0 -> no buy (it bought at 1,200 before).
        book = {"power_cell": {"best_buy": 0, "best_buy_qty": 0, "best_sell": 1100, "best_sell_qty": 50}}
        acts = bursar.plan_bursar_actions(book, {}, [], {}, set(), {}, 90000, self._pol(), treasury_cr=900000,
                                          resort_shortfalls=[("power_cell", 16)], base_id="a2cee88abdcb31db229c04315f0ef6e1")
        self.assertEqual(acts, [])

    def test_shortfall_counts_stock_held_anywhere_in_the_fleet(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "store").mkdir(parents=True)
            con = sqlite3.connect(str(data / "store" / "read.db"))
            con.executescript("""
                CREATE TABLE holdings (pilot TEXT, member TEXT, place TEXT, item TEXT, units INT, t INT);
                CREATE TABLE faction_storage (base TEXT, item TEXT, units INT, t INT);
                INSERT INTO holdings VALUES ('IFV A', 'Trade', 'procyon_colonial_station', 'power_cell', 9, 1);
                INSERT INTO holdings VALUES ('Faction', 'Faction', 'a2cee88abdcb31db229c04315f0ef6e1', 'power_cell', 4, 1);
                INSERT INTO faction_storage VALUES ('a2cee88abdcb31db229c04315f0ef6e1', 'power_cell', 4, 1);
            """)
            con.close()
            # 9 in a desk's storage + 4 at the resort = 13 of 16: 3 short (the old measure said 12).
            self.assertEqual(bursar._load_resort_shortfalls(data, self._pol()), [("power_cell", 3)])

    def test_restock_reservation_caps_the_item_fleet_wide(self):
        with tempfile.TemporaryDirectory() as tmp:
            t0 = 1796000000.0
            self.assertEqual(bursar._restock_reserve(tmp, "IFV A", "b1", "power_cell", 20, 32, now_t=t0), 20)
            self.assertEqual(bursar._restock_reserve(tmp, "IFV B", "b2", "power_cell", 20, 32, now_t=t0 + 5), 12)
            self.assertEqual(bursar._restock_reserve(tmp, "IFV C", "b3", "power_cell", 20, 32, now_t=t0 + 9), 0)
            # Reservations lapse after 10 minutes when no buy was booked.
            self.assertEqual(bursar._restock_reserve(tmp, "IFV C", "b3", "power_cell", 20, 32, now_t=t0 + 700), 20)



if __name__ == "__main__":
    unittest.main()
