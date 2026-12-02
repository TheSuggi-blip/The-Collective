#!/usr/bin/env python3
"""Serving our own station from the fleet's own goods (the resort's services and venues).

1. haul.py _pick_hub_upkeep: a station service good under the service floor (a dead market, workshop or shield)
   outranks every fuel job (one hauler: further slots stay routine) and carries a small shortfall from faction
   storage; under the treasury floor it is bought
   only with hub_upkeep_dead_service_buy_past_floor on, and then only the lot that brings the service back; a price
   cap of 0 never buys; the goods of a venue whose menu is not all on hand rank above a fully stocked venue's.
2. bursar.py consolidation lane: a desk docked where our faction keeps storage moves the station's goods from its
   personal storage into faction storage (deposit source=storage target=faction), service goods first, never an item
   it lists there, bounded per pass, one note per deposit; main() calls it with names that exist.
3. craft_net.py never_commercial: Trade neither makes for sale nor spends such a good; auto-discovery skips it.
4. The policy files carry the stage-0 changes (targets from burn, staples never bought, dead goods dropped).
Invented ids only; every case builds its own data folder and read.db.
"""
import ast
import inspect
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "game" / "fleet"))

import bursar  # noqa: E402
import craft_net  # noqa: E402
import haul  # noqa: E402

HAULER = "test-hauler"
ST = "st_own"          # our own station
LB = "npc_lb"          # an NPC station where our faction keeps a lockbox (not an own hub)
FAR = "npc_far"        # a second NPC station one jump further out


def _db(data):
    (data / "store").mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(data / "store" / "read.db"))
    con.executescript("""
        CREATE TABLE bases (base TEXT, name TEXT, system TEXT, poi TEXT, kind TEXT);
        CREATE TABLE places (system TEXT, poi TEXT, base TEXT, name TEXT, kind TEXT);
        CREATE TABLE faction_facilities (base TEXT, system TEXT, name TEXT, type TEXT, status TEXT, rent_per_cycle INTEGER, damaged INTEGER);
        CREATE TABLE faction_storage (base TEXT, item TEXT, units INTEGER);
        CREATE TABLE observations (kind TEXT, subject TEXT, t REAL);
        CREATE TABLE public_battles (system TEXT, category TEXT, t REAL);
        INSERT INTO bases VALUES ('st_own', 'St Own', 's_st', 'p_st', 'station');
        INSERT INTO faction_facilities VALUES ('npc_lb', 's_lb', 'Lockbox', 'faction_lockbox', 'active', 69, 0);
    """)
    con.commit()
    con.close()


def _empire(data, storage, facilities=(), treasury=100000):
    (data / "empire").mkdir(parents=True, exist_ok=True)
    (data / "stock").mkdir(parents=True, exist_ok=True)
    (data / "stock" / "storage.json").write_text(json.dumps({"pilots": {}}), encoding="ascii")
    facs = [{"base": ST, "type": "refueling_dock", "status": "active"}, {"base": LB, "type": "faction_lockbox", "status": "active"}]
    facs += [{"base": ST, "type": t, "status": "active"} for t in facilities]
    (data / "empire" / "empire.json").write_text(json.dumps({
        "faction": {"treasury": treasury},
        "members": [{"pilot": HAULER, "role": "Officer"}, {"pilot": "test-desk", "role": "Officer"}],
        "bases": [{"base": ST, "kind": "station"}],
        "facilities": facs,
        "faction_storage": [{"base": b, "item": i, "units": u} for b, i, u in storage],
    }), encoding="ascii")


class HaulServeTests(unittest.TestCase):
    """Our station: its refueling dock's bunker at 10% (a fuel job of urgency 10), its market dead (no authenticator)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="serve-haul-")
        self.data = Path(self.tmp.name)
        _db(self.data)
        self.base_map = {ST: ("s_st", "p_st", ST, "voidborn"), LB: ("s_lb", "p_lb", LB, "voidborn"),
                         FAR: ("s_far", "p_far", FAR, "voidborn")}
        self.lanes = {"s_st": ["s_lb"], "s_lb": ["s_st", "s_far"], "s_far": ["s_lb"]}
        self.pol = json.loads(json.dumps(haul.DEFAULT_POLICY))
        self.pol["hub_upkeep_targets"] = {"outpost": {}, "station": {"trade_authenticator": 40, "fuel_cell": 50}}
        self.pol["hub_bunker_fuel_targets"] = {"station": 5000}
        self.pol["hub_upkeep_max_unit_price"] = {"trade_authenticator": 1250, "fuel_cell": 130}
        self.pol["hub_upkeep_buy_treasury_floor"] = 500000

    def tearDown(self):
        self.tmp.cleanup()

    def pick(self, books=(), cash=20000, claimed=()):
        return haul._pick_hub_upkeep(self.data, HAULER, list(books), self.base_map, self.lanes, "s_lb", 200, cash,
                                     self.pol, set(claimed), now_t=1000.0)

    def test_dead_service_outranks_fuel_and_carries_a_small_lot_from_faction_storage(self):
        # 8 authenticators in the lockbox: under the routine lot of 20, over the dead-service lot of 5.
        _empire(self.data, [(ST, "fuel", 500), (LB, "trade_authenticator", 8), (LB, "fuel_cell", 400)])
        job = self.pick()
        self.assertIsNotNone(job)
        self.assertEqual((job["item"], job["mode"], job["source_target"], job["origin"][2], job["dest"][2], job["qty"]),
                         ("trade_authenticator", "transfer", "faction", LB, ST, 8), job)
        # Once it is claimed the bunker job is next: the fuel class itself is untouched.
        job2 = self.pick(claimed={"upkeep:%s:trade_authenticator" % ST, "upkeep:%s:trade_authenticator:s1" % ST,
                                  "upkeep:%s:trade_authenticator:s2" % ST, "upkeep:%s:trade_authenticator:s3" % ST})
        self.assertEqual((job2["item"], bool(job2.get("bunker_fill"))), ("fuel_cell", True), job2)

    def test_one_hauler_carries_a_dead_service_further_slots_stay_routine(self):
        _empire(self.data, [(ST, "fuel", 500), (LB, "trade_authenticator", 30), (LB, "fuel_cell", 400)])
        job = self.pick()
        self.assertEqual((job["job_key"], job["item"], job["qty"]), ("upkeep:%s:trade_authenticator" % ST, "trade_authenticator", 30), job)
        # The first slot is taken: a second hauler sees the good at routine urgency, so the bunker's fuel comes first.
        job2 = self.pick(claimed={"upkeep:%s:trade_authenticator" % ST})
        self.assertEqual((job2["item"], bool(job2.get("bunker_fill"))), ("fuel_cell", True), job2)

    def test_under_the_treasury_floor_a_dead_service_buys_only_with_the_switch_and_only_its_lot(self):
        _empire(self.data, [(ST, "fuel", 5000), (ST, "fuel_cell", 50)])
        books = [{"base": LB, "item": "trade_authenticator", "ask": 1000, "ask_qty": 500, "t": 990.0}]
        self.assertIsNone(self.pick(books))                     # floor 500,000 > treasury 100,000: no buy
        self.pol["hub_upkeep_dead_service_buy_past_floor"] = True
        job = self.pick(books)
        self.assertIsNotNone(job)
        self.assertEqual((job["item"], job["mode"], job["qty"]), ("trade_authenticator", "buy", 5), job)

    def test_a_price_cap_of_zero_never_buys(self):
        _empire(self.data, [(ST, "fuel", 5000), (ST, "fuel_cell", 50)], treasury=900000)
        self.pol["hub_upkeep_targets"]["station"] = {"frontier_rotgut": 68, "fuel_cell": 50}
        books = [{"base": LB, "item": "frontier_rotgut", "ask": 5, "ask_qty": 500, "t": 990.0}]
        self.pol["hub_upkeep_max_unit_price"] = {"frontier_rotgut": 0, "fuel_cell": 130}
        self.assertIsNone(self.pick(books))
        self.pol["hub_upkeep_max_unit_price"]["frontier_rotgut"] = 600
        job = self.pick(books)
        self.assertEqual((job["item"], job["mode"]), ("frontier_rotgut", "buy"), job)

    def test_goods_of_a_venue_short_of_its_menu_rank_above_a_stocked_venues(self):
        # Venue A holds its whole menu (dish_a 1 of 1 listed) but is under its restock target; venue B holds none.
        _empire(self.data, [(ST, "fuel", 5000), (ST, "fuel_cell", 50), (ST, "trade_authenticator", 40),
                            (ST, "dish_a", 1), (LB, "dish_a", 300), (LB, "dish_b", 300)], facilities=("venue_a", "venue_b"))
        self.pol["hub_upkeep_targets"]["station"] = {"dish_a": 100, "dish_b": 30, "fuel_cell": 50}
        self.pol["hub_upkeep_venue_goods"] = {"venue_a": {"menu": {"dish_a": 1}, "inputs": []},
                                              "venue_b": {"menu": {"dish_b": 1}, "inputs": []}}
        job = self.pick()
        self.assertEqual((job["item"], job["mode"], job["origin"][2]), ("dish_b", "transfer", LB), job)


def _repo_policy(root, venue_goods, targets):
    (root / "game").mkdir(parents=True, exist_ok=True)
    (root / "game" / "haul-policy.json").write_text(json.dumps({
        "hub_upkeep_targets": {"station": targets}, "hub_upkeep_venue_goods": venue_goods}), encoding="ascii")


class BursarConsolidateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="serve-bursar-")
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        _db(self.data)
        _empire(self.data, [(ST, "power_cell", 10)])
        _repo_policy(self.root, {"venue_x": {"menu": {"dish_x": 1}, "inputs": ["spice_x"]}},
                     {"dish_x": 68, "spice_x": 90, "power_cell": 120, "trade_authenticator": 40})
        self.pol = {"consolidate_to_faction": {"enabled": True, "max_kinds_per_pass": 3, "max_units_per_pass": 400, "min_lot": 5}}
        self.calls, self.notes = [], []

    def tearDown(self):
        self.tmp.cleanup()

    def raw(self, action, params=None, group="spacemolt"):
        self.calls.append((action, dict(params or {}), group))
        return {"structuredContent": {"ok": True}}

    def test_planner_service_goods_first_never_a_listed_item_bounded(self):
        items = {"dish_x", "spice_x", "power_cell", "trade_authenticator", "steel_plate"}
        stored = {"dish_x": 50, "spice_x": 900, "power_cell": 24, "trade_authenticator": 3, "steel_plate": 30, "ore_y": 500}
        orders = [{"order_id": "s1", "item_id": "dish_x", "side": "sell", "remaining": 4}]
        picks = bursar.plan_faction_consolidation(stored, orders, items, {"max_kinds_per_pass": 3, "max_units_per_pass": 100,
                                                                          "min_lot": 5}, values={"spice_x": 100.0})
        self.assertEqual(picks, [("power_cell", 24), ("steel_plate", 30), ("spice_x", 46)])

    def test_desk_at_our_station_moves_its_goods_into_faction_storage_up_to_the_target(self):
        stored = {"power_cell": 200, "dish_x": 12, "spice_x": 3, "ore_y": 80}
        moved = bursar.consolidate_to_faction(self.data, self.root, "test-desk", ST, stored, [], self.pol, self.raw,
                                              notes=self.notes, pause=0)
        # power_cell: target 120 - 10 in faction storage = 110; dish_x 12; spice_x under the lot; ore_y not a resort good.
        self.assertEqual([(c[1]["item_id"], c[1]["quantity"]) for c in self.calls], [("power_cell", 110), ("dish_x", 12)])
        for action, params, group in self.calls:
            self.assertEqual((action, group, params["source"], params["target"]), ("deposit", "spacemolt_storage", "storage", "faction"))
        self.assertEqual(moved, 122)
        self.assertEqual(stored, {"power_cell": 90, "dish_x": 0, "spice_x": 3, "ore_y": 80})
        self.assertEqual(len(self.notes), 2)
        self.assertTrue(self.notes[0].startswith("consolidate 110 power_cell -> faction @ "), self.notes)

    def test_lockbox_hub_moves_all_and_a_station_without_faction_storage_moves_nothing(self):
        stored = {"spice_x": 900}
        bursar.consolidate_to_faction(self.data, self.root, "test-desk", LB, stored, [], self.pol, self.raw, notes=self.notes, pause=0)
        self.assertEqual([(c[1]["item_id"], c[1]["quantity"]) for c in self.calls], [("spice_x", 400)])
        self.calls[:] = []
        self.assertEqual(bursar.consolidate_to_faction(self.data, self.root, "test-desk", "npc_other", {"spice_x": 900}, [],
                                                       self.pol, self.raw, pause=0), 0)
        self.assertEqual(self.calls, [])
        off = {"consolidate_to_faction": {"enabled": False}}
        self.assertEqual(bursar.consolidate_to_faction(self.data, self.root, "test-desk", LB, {"spice_x": 900}, [], off, self.raw, pause=0), 0)

    def test_a_refused_deposit_stops_the_pass_with_one_note(self):
        def refusing(action, params=None, group="spacemolt"):
            self.calls.append((action, params, group))
            return {"error": "storage_offline"}
        stored = {"power_cell": 50, "dish_x": 20}
        self.assertEqual(bursar.consolidate_to_faction(self.data, self.root, "test-desk", ST, stored, [], self.pol, refusing,
                                                       notes=self.notes, pause=0), 0)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(stored, {"power_cell": 50, "dish_x": 20})
        self.assertEqual(len(self.notes), 1)
        self.assertIn("consolidate err power_cell", self.notes[0])

    def test_main_calls_the_lane_with_names_bound_in_main(self):
        tree = ast.parse(inspect.getsource(bursar.main))
        fn = tree.body[0]
        bound = {a.arg for a in fn.args.args} | set(dir(bursar)) | set(dir(__builtins__) if isinstance(__builtins__, dict) is False else __builtins__)
        for node in ast.walk(fn):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                bound.add(node.id)
            elif isinstance(node, (ast.FunctionDef, ast.ExceptHandler)) and getattr(node, "name", None):
                bound.add(node.name)
        calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and getattr(n.func, "id", "") in ("consolidate_to_faction", "_consolidate_items")]
        self.assertEqual(len(calls), 2)
        for c in calls:
            used = {n.id for n in ast.walk(c) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
            self.assertEqual(used - bound, set(), ast.dump(c)[:200])


class NeverCommercialTests(unittest.TestCase):
    def world(self, never=()):
        rec = lambda rid, ins, out: {"id": rid, "name": rid, "facility_only": False, "time": 1.0, "inputs": ins, "outputs": [(out, 1)]}
        return {
            "recipes": {"cook_dish": rec("cook_dish", [("meat_x", 1)], "dish_x"),
                        "mix_tonic": rec("mix_tonic", [("condensate_x", 1)], "tonic_x"),
                        "bend_bolt": rec("bend_bolt", [("iron_x", 1)], "bolt_x")},
            "books_by_base": {"hub": {"dish_x": {"bid": 900, "bid_qty": 50}, "tonic_x": {"bid": 800, "bid_qty": 50},
                                      "bolt_x": {"bid": 400, "bid_qty": 50}}},
            "global_bid": {"dish_x": (900.0, 50), "tonic_x": (800.0, 50), "bolt_x": (400.0, 50)},
            "item_vals": {"meat_x": 5.0, "condensate_x": 5.0, "iron_x": 5.0},
            "stock_by_item": {}, "reserve_items": set(), "owned_stations": [],
            "demand": {"enabled": True, "auto_discover_profitable": True, "min_margin_pct": 0.2, "min_profit_cr": 10,
                       "min_bid_qty": 5, "never_commercial": list(never)},
        }

    def test_trade_neither_makes_nor_spends_a_never_commercial_good(self):
        pol = {"enabled": True, "max_runs_per_cycle": 5, "trade": {"enabled": True, "min_margin_pct": 0.1, "min_profit_cr": 10, "min_bid_qty": 1}}
        stored = {"meat_x": 10, "condensate_x": 10, "iron_x": 10}
        self.assertEqual(craft_net.pick_craft_job("Trade", "hub", stored, 50000, self.world(), pol)["makes"], "dish_x")
        job = craft_net.pick_craft_job("Trade", "hub", stored, 50000, self.world(("dish_x", "condensate_x")), pol)
        self.assertEqual(job["makes"], "bolt_x", job)
        raw = craft_net.expand_demand_raw_inputs(self.world(("dish_x",)))
        self.assertNotIn("meat_x", raw)
        self.assertIn("iron_x", raw)


class PolicyFilesTests(unittest.TestCase):
    def test_stage0_policy(self):
        hp = json.loads((ROOT / "game" / "haul-policy.json").read_text(encoding="ascii"))
        cd = json.loads((ROOT / "game" / "craft-demand.json").read_text(encoding="ascii"))
        bp = json.loads((ROOT / "game" / "bursar-policy.json").read_text(encoding="ascii"))
        st, caps = hp["hub_upkeep_targets"]["station"], hp["hub_upkeep_max_unit_price"]
        for gone in ("catalytic_scrubber_cartridge", "liquid_hydrogen"):
            self.assertNotIn(gone, st)
        for staple in ("nebula_stellar_vintage", "solarian_gourmet_rations", "frontier_rotgut", "frontier_spore_spirits", "crimson_bloodwine"):
            self.assertEqual(caps.get(staple), 0, staple)
            self.assertNotIn(staple, cd["industrial_targets"])
        for new in ("crystal_melt", "verdigris_curd", "levity_bladder", "crystallized_biogas", "cobalt_ink", "superfluid_vial",
                    "prism_charged_ichor", "radiant_bile", "ember_gland", "caustic_sac", "krypton_bladder", "noble_condensate",
                    "quantum_silk", "whale_oil", "fermentation_culture", "bioluminescent_algae"):
            self.assertGreater(st.get(new, 0), 0, new)
            self.assertIn(new, caps, new)
        menus = set()
        for v in hp["hub_upkeep_venue_goods"].values():
            menus.update(v["menu"])
        for item, listed_n in ((i, sum(int(v["menu"].get(i) or 0) for v in hp["hub_upkeep_venue_goods"].values())) for i in menus):
            if item in st:
                self.assertLessEqual(st[item], 14 * 9.6 * listed_n + 1, item)   # never more than 14 days of burn
            self.assertNotIn(item, cd["commercial_targets"], item)
        for k in ("trade_authenticator", "focused_crystal", "power_cell", "coolant_fluid"):
            self.assertIn(k, hp["hub_upkeep_service_goods"])
        # The switch itself is an operator's choice (no test pins it); what it may buy past the floor stays one small lot.
        self.assertIsInstance(hp["hub_upkeep_dead_service_buy_past_floor"], bool)
        self.assertLessEqual(int(hp["hub_upkeep_dead_service_lot"]), 5)
        for k in ("smoked_xeno_delicacy", "radiant_tonic", "bell_jelly_bubbly", "cinderspice", "liquid_nitrogen", "honeyglobe"):
            self.assertIn(k, cd["station_craft_targets"], k)
        self.assertIn("noble_condensate", cd["never_commercial"])
        self.assertTrue(bp["consolidate_to_faction"]["enabled"])
        self.assertFalse(bp["resort_restock"]["enabled"])


if __name__ == "__main__":
    unittest.main()
