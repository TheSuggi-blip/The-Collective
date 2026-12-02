#!/usr/bin/env python3
import importlib.util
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


haul = _load("haul_test_mod", ROOT / "game" / "fleet" / "haul.py")


class HaulEngineTests(unittest.TestCase):
    def setUp(self):
        self.base_map = {
            "base_a": ("sys_a", "p_a", "base_a", "voidborn"),
            "base_b": ("sys_b", "p_b", "base_b", "voidborn"),
            "base_w": ("sys_w", "p_w", "base_w", ""),
        }
        self.lanes = {"sys_a": ["sys_b", "sys_w"], "sys_b": ["sys_a"], "sys_w": ["sys_a"]}

    def test_freight_picker_enforces_policed_collateral_hazmat_and_partner_priority(self):
        entries = [
            {"id": "lawless_high", "origin_base_id": "base_a", "destination_base_id": "base_w", "base_reward": 9000, "collateral": 0, "package_id": "p1"},
            {"id": "hazmat_job", "origin_base_id": "base_a", "destination_base_id": "base_b", "base_reward": 5000, "collateral": 0, "requires_hazmat": True, "package_id": "p2"},
            {"id": "pub_job", "origin_base_id": "base_a", "destination_base_id": "base_b", "base_reward": 2000, "collateral": 1000, "package_id": "p3"},
            {"id": "hexc_job", "origin_base_id": "base_a", "destination_base_id": "base_b", "base_reward": 1800, "collateral": 1000, "shipper_tag": "HEXC", "package_id": "p4"},
        ]
        # Neutral partner HEXC (1800 * 1.25 = 2250) beats generic pub_job (2000); lawless & hazmat rejected
        pick = haul.pick_freight_contract(entries, "sys_a", self.base_map, self.lanes, haul.DEFAULT_POLICY, 20000, False, {"HEXC": "Hex"}, set())
        self.assertIsNotNone(pick)
        self.assertEqual(pick["cid"], "hexc_job")
        self.assertEqual(pick["partner"], "HEXC")
        # Claiming hexc_job makes next hauler pick pub_job
        pick2 = haul.pick_freight_contract(entries, "sys_a", self.base_map, self.lanes, haul.DEFAULT_POLICY, 20000, False, {"HEXC": "Hex"}, {"freight:hexc_job"})
        self.assertEqual(pick2["cid"], "pub_job")

    def test_arbitrage_picker_and_atomic_claims(self):
        now_t = time.time()
        books = [
            {"base": "base_a", "item": "durasteel_plate", "ask": 100, "ask_qty": 50, "bid": 80, "bid_qty": 10, "t": now_t - 60},
            {"base": "base_b", "item": "durasteel_plate", "ask": 180, "ask_qty": 10, "bid": 150, "bid_qty": 40, "t": now_t - 60},
            {"base": "base_w", "item": "durasteel_plate", "ask": 500, "ask_qty": 10, "bid": 400, "bid_qty": 40, "t": now_t - 60},
        ]
        job = haul.pick_arbitrage_job(books, self.base_map, self.lanes, "sys_a", 30, 10000, haul.DEFAULT_POLICY, set(), now_t=now_t)
        self.assertIsNotNone(job)
        self.assertEqual(job["item"], "durasteel_plate")
        self.assertEqual(job["buy_loc"][2], "base_a")
        self.assertEqual(job["sell_loc"][2], "base_b")
        self.assertEqual(job["qty"], 30)
        # Atomic claim prevents duplicate assignment
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(haul.claim_job(tmp, "hauler-1", job["job_key"], now_t=now_t))
            self.assertFalse(haul.claim_job(tmp, "hauler-2", job["job_key"], now_t=now_t))
            haul.release_job(tmp, "hauler-1")
            self.assertTrue(haul.claim_job(tmp, "hauler-2", job["job_key"], now_t=now_t))


    def test_sell_bid_claim_fresh_books_and_freight_hold_cap(self):
        now_t = time.time()
        entries = [{"id": "c1", "origin_base_id": "base_a", "destination_base_id": "base_b", "base_reward": 2000, "collateral": 1000, "volume": 100}]
        self.assertIsNone(haul.pick_freight_contract(entries, "sys_a", self.base_map, self.lanes, haul.DEFAULT_POLICY, 20000, False, {}, set(), hold_cap=65))
        self.assertIsNotNone(haul.pick_freight_contract(entries, "sys_a", self.base_map, self.lanes, haul.DEFAULT_POLICY, 20000, False, {}, set(), hold_cap=120))
        stale = [
            {"base": "base_a", "item": "control_node", "ask": 100, "ask_qty": 30, "bid": 80, "bid_qty": 10, "t": now_t - 3600},
            {"base": "base_b", "item": "control_node", "ask": 200, "ask_qty": 10, "bid": 160, "bid_qty": 30, "t": now_t - 60},
        ]
        self.assertIsNone(haul.pick_arbitrage_job(stale, self.base_map, self.lanes, "sys_a", 30, 10000, haul.DEFAULT_POLICY, set(), now_t=now_t))
        fresh = [
            {"base": "base_a", "item": "control_node", "ask": 100, "ask_qty": 30, "bid": 80, "bid_qty": 10, "t": now_t - 60},
            {"base": "base_b", "item": "control_node", "ask": 200, "ask_qty": 10, "bid": 160, "bid_qty": 30, "t": now_t - 60},
        ]
        j = haul.pick_arbitrage_job(fresh, self.base_map, self.lanes, "sys_a", 30, 10000, haul.DEFAULT_POLICY, set(), now_t=now_t)
        self.assertEqual(j["job_key"], "arb-bid:base_b:control_node")
        self.assertIsNone(haul.pick_arbitrage_job(fresh, self.base_map, self.lanes, "sys_a", 30, 10000, haul.DEFAULT_POLICY, {"arb-bid:base_b:control_node"}, now_t=now_t))

    def test_global_optimal_assignment_gives_spread_to_closest_biggest_hauler(self):
        now_t = time.time()
        books = [
            {"base": "base_a", "item": "lead_shielding", "ask": 100, "ask_qty": 100, "bid": 80, "bid_qty": 10, "t": now_t - 60},
            {"base": "base_b", "item": "lead_shielding", "ask": 300, "ask_qty": 10, "bid": 250, "bid_qty": 100, "t": now_t - 60},
        ]
        peers = [
            {"pilot": "hauler-far", "system": "sys_b", "hold_cap": 65, "avail_cash": 20000, "has_hazmat": False},
            {"pilot": "hauler-near", "system": "sys_a", "hold_cap": 480, "avail_cash": 30000, "has_hazmat": False},
        ]
        assigned = haul.assign_optimal_arbitrage(books, self.base_map, self.lanes, peers, haul.DEFAULT_POLICY, set(), now_t=now_t)
        self.assertIn("hauler-near", assigned)
        self.assertNotIn("hauler-far", assigned)
        self.assertEqual(assigned["hauler-near"]["job_key"], "arb-bid:base_b:lead_shielding")
        self.assertGreater(assigned["hauler-near"]["qty"], 65)


    def test_internal_supply_reads_live_need_status_and_supply_status(self):
        """_pick_internal_supply reads short items from live need_status and supply_status tables."""
        import sqlite3, tempfile, json
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            (data / "store").mkdir(parents=True, exist_ok=True)
            (data / "stock").mkdir(parents=True, exist_ok=True)
            con = sqlite3.connect(str(data / "store" / "read.db"))
            con.executescript("""
                CREATE TABLE need_status (id TEXT, short_items TEXT);
                CREATE TABLE supply_status (item TEXT, stock INTEGER, keep INTEGER);
                INSERT INTO need_status VALUES ('atria', 'foil_scale 500, alloy_scale 200');
                INSERT INTO supply_status VALUES ('iron_ore', 45000, 60000), ('copper_ore', 80000, 50000);
            """)
            con.commit()
            con.close()
            (data / "stock" / "storage.json").write_text(json.dumps({
                "pilots": {
                    "hauler-1": {
                        "outer_base": {"iron_ore": 120, "copper_ore": 500, "foil_scale": 50},
                    }
                }
            }), encoding="ascii")
            base_map = {
                "outer_base": ("sys_out", "poi_out", "outer_base", True, "voidborn"),
                "node_beta_industrial_station": ("node_beta", "poi_nb", "node_beta_industrial_station", True, "voidborn"),
            }
            lanes = {"sys_out": {"node_beta"}, "node_beta": {"sys_out"}}
            pol = {"policed_only": True, "home_bases": ["node_beta_industrial_station"], "max_jumps_pickup": 10, "max_jumps_delivery": 10}
            job = haul._pick_internal_supply(str(data), "hauler-1", base_map, lanes, "sys_out", 100, pol, set())
            self.assertIsNotNone(job)
            self.assertIn(job["item"], ("iron_ore", "foil_scale"))
            self.assertEqual(job["dest"][2], "node_beta_industrial_station")


class TestHaulPickerCallSignatures(unittest.TestCase):
    def test_all_internal_picker_calls_match_signatures(self):
        import ast, inspect
        src = (ROOT / "game" / "fleet" / "haul.py").read_text(encoding="ascii")
        tree = ast.parse(src)
        checked = 0
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id.startswith("_pick_"):
                fn = getattr(haul, node.func.id, None)
                self.assertIsNotNone(fn, "Missing picker %s" % node.func.id)
                sig = inspect.signature(fn)
                pos = [None] * len(node.args)
                kws = {kw.arg: None for kw in node.keywords if kw.arg}
                sig.bind(*pos, **kws)
                checked += 1
        self.assertGreaterEqual(checked, 4)




class TestHaulItemSizes(unittest.TestCase):
    def test_item_size_halves_liquidation_qty(self):
        self.assertEqual(haul._cap_units(286, "lead_ore", {"lead_ore": 2}), 143)
        self.assertEqual(haul._cap_units(110, "plasma_gas", {"plasma_gas": 2}), 55)
        self.assertEqual(haul._cap_units(110, "hydrogen_gas", {"lead_ore": 2}), 110)




class TestFuelRescueAndCoreSpine(unittest.TestCase):
    def test_fuel_rescue_docked_gift_and_undocked_pump(self):
        import sqlite3, tempfile
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            (data / "store").mkdir(parents=True)
            (data / "fleet").mkdir(parents=True)
            (data / "empire").mkdir(parents=True)
            db = data / "store" / "read.db"
            con = sqlite3.connect(str(db))
            con.execute("CREATE TABLE faction_storage (base TEXT, item TEXT, units INTEGER)")
            con.execute("INSERT INTO faction_storage VALUES ('hub_base', 'fuel_cell', 50)")
            con.execute("CREATE TABLE ships (pilot TEXT, system TEXT, poi TEXT, docked INTEGER, base TEXT, fuel INTEGER, max_fuel INTEGER, status TEXT)")
            con.execute("INSERT INTO ships VALUES ('GSV Dominion', 'beid', 'beid_st', 1, 'beid_base', 0, 130, 'connected')")
            con.execute("INSERT INTO ships VALUES ('VSV Binnacle', 'longshore', 'longshore_gas', 0, NULL, 0, 120, 'connected')")
            con.commit()
            con.close()
            base_map = {
                "hub_base": ("hub", "hub_p", "hub_base", True),
                "beid_base": ("beid", "beid_st", "beid_base", False),
            }
            lanes = {"hub": ["beid", "longshore"], "beid": ["hub"], "longshore": ["hub"]}
            pol = {"fuel_rescue_enabled": True, "fuel_rescue_max_fuel": 2, "fuel_rescue_max_jumps": 10, "fuel_rescue_cells": 5, "fuel_rescue_max_cell_price": 150}
            books = [{"base": "hub_base", "item": "fuel_cell", "ask": 95, "ask_qty": 100}]
            # Without refueling_pump -> picks docked gift_cells rescue for GSV Dominion
            r1 = haul._pick_fuel_rescue(data, "LSV Tanker", books, base_map, lanes, "hub", 60, 20000, pol, set(), has_pump=False)
            self.assertIsNotNone(r1)
            self.assertEqual(r1["mode"], "gift_cells")
            self.assertEqual(r1["target_pilot"], "GSV Dominion")
            # With refueling_pump and GSV Dominion already claimed -> picks undocked pump_poi for VSV Binnacle
            r2 = haul._pick_fuel_rescue(data, "LSV Tanker", books, base_map, lanes, "hub", 60, 20000, pol, {"rescue:GSV Dominion"}, has_pump=True)
            self.assertIsNotNone(r2)
            self.assertEqual(r2["mode"], "pump_poi")
            self.assertEqual(r2["target_pilot"], "VSV Binnacle")

    def test_owned_station_arbitrage_allowed_when_policed_only(self):
        base_map = {
            "sol_base": ("sol", "sol_p", "sol_base", True),
            "rc_base": ("ridgecrest", "rc_p", "rc_base", False),
        }
        lanes = {"sol": ["ridgecrest"], "ridgecrest": ["sol"]}
        books = [
            {"base": "sol_base", "item": "titanium_ore", "ask": 100, "ask_qty": 200, "bid": 80, "bid_qty": 50, "t": 1000},
            {"base": "rc_base", "item": "titanium_ore", "ask": 180, "ask_qty": 50, "bid": 150, "bid_qty": 200, "t": 1000},
        ]
        peers = [{"pilot": "MCV Express", "system": "sol", "hold_cap": 100, "avail_cash": 30000}]
        pol = {"policed_only": True, "allow_owned_stations_in_arb": True, "min_margin_pct": 0.15, "min_cr_per_jump": 50, "min_total_profit": 200, "min_arb_bid_qty": 10}
        got = haul.assign_optimal_arbitrage(books, base_map, lanes, peers, pol, set(), now_t=1010, owned_bases={"rc_base"})
        self.assertIn("MCV Express", got)
        self.assertEqual(got["MCV Express"]["sell_loc"][2], "rc_base")


class TestMarketGuardPackage2(unittest.TestCase):
    """Liquidation floor on the price oracle, collapsed-fair catalog guard and the phantom-bid age rule (forensic
    review 2026-12-02). Each test builds its own data folder: a read.db with the tables the pickers read, the oracle
    file, the pilot's storage."""

    def setUp(self):
        import worldcache
        worldcache.clear()
        self.tmp = tempfile.TemporaryDirectory(prefix="haul-mg2-test-")
        self.data = Path(self.tmp.name) / "data"
        for sub in ("store", "stock", "fleet", "empire"):
            (self.data / sub).mkdir(parents=True, exist_ok=True)
        self.now = float(int(time.time()))      # read_price_oracle drops records older than a day on the real clock
        # sys_a -- sys_b -- sys_c -- sys_d: the pilot and its storage sit at base_a
        self.base_map = {
            "base_a": ("sys_a", "p_a", "base_a", "voidborn"),
            "base_a2": ("sys_a", "p_a2", "base_a2", "voidborn"),
            "base_b": ("sys_b", "p_b", "base_b", "voidborn"),
            "base_c": ("sys_c", "p_c", "base_c", "voidborn"),
            "base_d": ("sys_d", "p_d", "base_d", "voidborn"),
        }
        self.lanes = {"sys_a": ["sys_b"], "sys_b": ["sys_a", "sys_c"], "sys_c": ["sys_b", "sys_d"], "sys_d": ["sys_c"]}

    def tearDown(self):
        import worldcache
        worldcache.clear()
        self.tmp.cleanup()

    def _world(self, items, oracle, storage, moves=(), stations=(), places=()):
        import json
        import sqlite3
        con = sqlite3.connect(str(self.data / "store" / "read.db"))
        con.executescript("""
            CREATE TABLE items (id TEXT, base_value INTEGER, size INTEGER);
            CREATE TABLE moves (base TEXT, item TEXT, t INTEGER, bid REAL, bid_qty REAL, ask REAL, ask_qty REAL);
            CREATE TABLE stations (name TEXT, kind TEXT, system TEXT, tag TEXT, condition TEXT, wrecked INTEGER);
            CREATE TABLE places (system TEXT, poi TEXT, name TEXT, base TEXT);
        """)
        con.executemany("INSERT INTO items VALUES (?, ?, 1)", list(items.items()))
        con.executemany("INSERT INTO moves VALUES (?, ?, ?, ?, 10, 0, 0)", list(moves))
        con.executemany("INSERT INTO stations VALUES (?, 'station', ?, ?, ?, ?)", list(stations))
        con.executemany("INSERT INTO places VALUES (?, ?, ?, ?)", list(places))
        con.commit()
        con.close()
        recs = {}
        for iid, rec in oracle.items():
            r = {"spoof_risk": "LOW", "ask_ref": 0.0, "ask_stations": 0, "t": int(self.now)}
            r.update(rec)
            recs[iid] = r
        (self.data / "fleet" / "price_oracle.json").write_text(json.dumps({"updated_at": int(self.now), "items": recs}), encoding="ascii")
        (self.data / "stock" / "storage.json").write_text(json.dumps({"pilots": {"LSV Test": {"stations": {"base_a": storage}}}}), encoding="ascii")

    def _liq(self, books, policy=None, stats=None):
        pol = dict(haul.DEFAULT_POLICY)
        pol.update(policy or {})
        return haul._pick_surplus_liquidation(str(self.data), "LSV Test", books, self.base_map, self.lanes, "sys_a", 100, pol, set(),
                                              now_t=self.now, stats=stats)

    def test_liquidation_skips_bid_below_oracle_floor_and_takes_one_above(self):
        # crystal_melt: oracle fair 597 (THIN), 23 stations ask 544 -> reference 544, floor 0.72 x 544 = 391.68.
        # The catalog says 18 cr: the catalog guard must not apply to an item worth far more than its catalog value.
        self._world({"crystal_melt": 18}, {"crystal_melt": {"fair_price": 597.0, "spoof_risk": "THIN", "ask_ref": 544.0, "ask_stations": 23}},
                    {"crystal_melt": 60})
        wall = {"base": "base_b", "item": "crystal_melt", "bid": 54, "bid_qty": 500, "t": self.now - 60}
        good = {"base": "base_c", "item": "crystal_melt", "bid": 450, "bid_qty": 40, "t": self.now - 60}
        stats = {}
        self.assertIsNone(self._liq([wall], stats=stats))
        self.assertEqual(stats.get("floor"), 1)
        self.assertEqual(stats.get("floor_new"), 1)          # the old spot rule (0.70 x the 54 cr wall's median) let it through
        job = self._liq([wall, good])
        self.assertIsNotNone(job)
        self.assertEqual(job["dest"][2], "base_c")
        self.assertEqual(job["est_bid"], 450)
        self.assertAlmostEqual(job["floor_bid"], 391.68, places=2)
        self.assertEqual(job["floor_why"], "fair_askcap")
        # an explicit ratio of 0 switches the oracle floor off (no `or default` trap)
        job0 = self._liq([wall], policy={"liquidate_fair_floor_ratio": 0})
        self.assertIsNotNone(job0)
        self.assertEqual(job0["dest"][2], "base_b")

    def test_collapsed_fair_is_floored_at_half_the_catalog_value(self):
        # phase_crystal: the oracle's fair collapsed to 2 cr on penny bids although the catalog says 500.
        self._world({"phase_crystal": 500, "salt": 20}, {"phase_crystal": {"fair_price": 2.0}, "salt": {"fair_price": 2.0}},
                    {"phase_crystal": 50, "salt": 900})
        self.assertEqual(haul._liq_floor({"fair_price": 2.0}, 500, 0.0, haul.DEFAULT_POLICY)[:2], (250.0, "collapsed"))
        self.assertEqual(haul._liq_floor(None, 500, 0.0, haul.DEFAULT_POLICY)[:2], (250.0, "no_fair_catalog"))
        self.assertEqual(haul._liq_floor({"fair_price": 2.0}, 20, 0.0, haul.DEFAULT_POLICY)[0], 0.72 * 2.0)   # cheap catalog: no guard
        # no oracle entry: the live cross-station median stands in (old 0.70 rule), and a THIN fair can be distrusted by policy
        self.assertEqual(haul._liq_floor(None, 20, 100.0, haul.DEFAULT_POLICY)[:2], (70.0, "spot"))
        self.assertEqual(haul._liq_floor(None, 0, 15.0, haul.DEFAULT_POLICY)[:2], (0.0, "none"))
        thin = {"fair_price": 600.0, "spoof_risk": "THIN"}
        self.assertEqual(haul._liq_floor(thin, 20, 100.0, haul.DEFAULT_POLICY)[:2], (0.72 * 600.0, "fair"))
        self.assertEqual(haul._liq_floor(thin, 20, 100.0, dict(haul.DEFAULT_POLICY, liquidate_untrusted_fair_risks=["THIN"]))[:2], (70.0, "spot"))
        penny = {"base": "base_b", "item": "phase_crystal", "bid": 30, "bid_qty": 500, "t": self.now - 60}
        self.assertIsNone(self._liq([penny]))
        real = {"base": "base_b", "item": "phase_crystal", "bid": 260, "bid_qty": 50, "t": self.now - 60}
        job = self._liq([penny, real])
        self.assertEqual((job["item"], job["est_bid"], job["floor_why"]), ("phase_crystal", 260, "collapsed"))
        # salt (catalog 20) keeps liquidating into its 2-3 cr glut wall
        glut = {"base": "base_b", "item": "salt", "bid": 3, "bid_qty": 900, "t": self.now - 60}
        job2 = self._liq([glut])
        self.assertEqual(job2["item"], "salt")

    def _hist_world(self, bid_moves, stations=(), places=()):
        self._world({"lead_shielding": 100, "control_node": 1500}, {"lead_shielding": {"fair_price": 240.0}, "control_node": {"fair_price": 1800.0}},
                    {"lead_shielding": 30}, moves=bid_moves, stations=stations, places=places)
        hist = haul._load_bid_history_uncached(str(self.data), now_t=self.now)
        self.assertIsNotNone(hist)
        return hist

    def test_phantom_bid_age_rule_young_refused_old_accepted(self):
        now = self.now
        hist = self._hist_world([
            ("base_b", "lead_shielding", now - 9 * 3600, 240),    # before the 6 h window: the state when it opened
            ("base_b", "lead_shielding", now - 20 * 60, 250),     # stepped up 20 min ago: 240 has stood, 250 has not
            ("base_c", "lead_shielding", now - 25 * 60, 900),     # a phantom 900 bid that appeared 25 min ago
            ("base_c", "lead_shielding", now - 3 * 3600, 0),      # ...where no bid stood before
            ("base_d", "lead_shielding", now - 10 * 60, 260),     # only a young change in the window: earlier unknown
        ])
        age = 60 * 60
        self.assertEqual(haul._aged_bid(hist, "base_b", "lead_shielding", 250, age, now), 240)
        self.assertEqual(haul._aged_bid(hist, "base_c", "lead_shielding", 900, age, now), 0.0)
        self.assertEqual(haul._aged_bid(hist, "base_c", "lead_shielding", 900, 20 * 60, now), 900)     # old enough for 20 min
        self.assertEqual(haul._aged_bid(hist, "base_d", "lead_shielding", 260, age, now), 0.0)
        self.assertEqual(haul._aged_bid(hist, "base_a", "lead_shielding", 230, age, now), 230)        # never moved: long-standing
        self.assertEqual(haul._aged_bid(None, "base_c", "lead_shielding", 900, age, now), 900)        # no history: rule off
        self.assertEqual(haul._aged_bid(hist, "base_c", "lead_shielding", 900, 0, now), 900)          # age 0: rule off
        # arbitrage: ask 100 at base_a; the young 900 phantom at base_c loses to the old 240 bid at base_b
        books = [
            {"base": "base_a", "item": "lead_shielding", "ask": 100, "ask_qty": 100, "bid": 80, "bid_qty": 10, "t": now - 60},
            {"base": "base_b", "item": "lead_shielding", "ask": 300, "ask_qty": 10, "bid": 250, "bid_qty": 100, "t": now - 60},
            {"base": "base_c", "item": "lead_shielding", "ask": 950, "ask_qty": 10, "bid": 900, "bid_qty": 100, "t": now - 60},
        ]
        peers = [{"pilot": "LSV Test", "system": "sys_a", "hold_cap": 100, "avail_cash": 30000}]
        pol = dict(haul.DEFAULT_POLICY, min_margin_pct=0.2, min_cr_per_jump=10, min_total_profit=100)
        old = haul.assign_optimal_arbitrage(books, self.base_map, self.lanes, peers, pol, set(), now_t=now)["LSV Test"]
        self.assertEqual(old["sell_loc"][2], "base_c")                      # without history: lured by the phantom
        new = haul.assign_optimal_arbitrage(books, self.base_map, self.lanes, peers, pol, set(), now_t=now, bid_hist=hist)["LSV Test"]
        self.assertEqual((new["sell_loc"][2], new["est_bid"]), ("base_b", 240))
        only_phantom = [books[0], books[2]]
        self.assertEqual(haul.assign_optimal_arbitrage(only_phantom, self.base_map, self.lanes, peers, pol, set(), now_t=now, bid_hist=hist), {})
        self.assertIsNone(haul.pick_arbitrage_job(only_phantom, self.base_map, self.lanes, "sys_a", 100, 30000, pol, set(), now_t=now, bid_hist=hist))
        self.assertEqual(haul.pick_arbitrage_job(books, self.base_map, self.lanes, "sys_a", 100, 30000, pol, set(), now_t=now, bid_hist=hist)["sell_loc"][2], "base_b")

    def test_phantom_bid_rule_exempts_same_station_and_one_jump_liquidations(self):
        now = self.now
        self._hist_world([
            ("base_a2", "lead_shielding", now - 3 * 3600, 0),
            ("base_a2", "lead_shielding", now - 5 * 60, 230),      # appeared 5 min ago in the pilot's own system
            ("base_c", "lead_shielding", now - 3 * 3600, 0),
            ("base_c", "lead_shielding", now - 5 * 60, 230),       # the same young bid two jumps away
        ])
        near = {"base": "base_a2", "item": "lead_shielding", "bid": 230, "bid_qty": 50, "t": now - 60}
        far = {"base": "base_c", "item": "lead_shielding", "bid": 230, "bid_qty": 50, "t": now - 60}
        job = self._liq([near])
        self.assertEqual((job["dest"][2], job["est_bid"]), ("base_a2", 230))
        stats = {}
        self.assertIsNone(self._liq([far], stats=stats))
        self.assertEqual(stats.get("young"), 1)
        self.assertIsNotNone(self._liq([far], policy={"liquidate_min_bid_age_minutes": 0}))

    def test_damaged_npc_station_repair_bid_is_exempt_from_the_age_rule(self):
        now = self.now
        hist = self._hist_world(
            [("base_c", "control_node", now - 3 * 3600, 0), ("base_c", "control_node", now - 10 * 60, 9000)],
            stations=[("Wrecked Hub", "sys_c", "", "critical", 1), ("Player Hub", "sys_d", "ABCD", "critical", 1)],
            places=[("sys_c", "p_c", "Wrecked Hub", "base_c"), ("sys_d", "p_d", "Player Hub", "base_d")])
        self.assertEqual(hist["npc_damaged"], frozenset({"base_c"}))
        self.assertEqual(haul._aged_bid(hist, "base_c", "control_node", 9000, 3600, now, base_value=1500), 9000)
        self.assertEqual(haul._aged_bid(hist, "base_c", "control_node", 16000, 3600, now, base_value=1500), 0.0)   # above 10x catalog
        self.assertEqual(haul._aged_bid(hist, "base_c", "control_node", 9000, 3600, now, base_value=1500,
                                        policy={"bid_age_exempt_damaged_npc": False}), 0.0)

    def test_policies_carry_the_new_keys_and_arbitrage_sells_at_cost(self):
        import json
        for name in ("haul-policy.json", "haul-policy-trade.json"):
            pol = json.loads((ROOT / "game" / name).read_text(encoding="ascii"))
            self.assertEqual(pol["liquidate_fair_floor_ratio"], 0.72)
            self.assertEqual(pol["arb_min_bid_age_minutes"], 60)
            self.assertEqual(pol["arb_min_sell_vs_cost"], 1.0)
        src = (ROOT / "game" / "fleet" / "haul.py").read_text(encoding="ascii")
        self.assertNotIn("live_ask * 0.92", src)
        self.assertEqual(src.count('raw("sell"') + src.count('raw("buy"'), src.count("log_fills(_r") + src.count("log_fills(d,") + src.count("log_fills(rb,"))


if __name__ == "__main__":
    unittest.main()
