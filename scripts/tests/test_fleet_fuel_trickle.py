#!/usr/bin/env python3
"""The desks' fuel trickle, the upkeep lane's cash brake at the central depot, the desks' worlds served stale.

1. bursar.fuel_trickle: a desk at a lockbox base cracks our own gas into fuel cells with ONE craft command (inputs
   from its own storage there, else from faction storage; cells into faction storage) and moves no goods first: the
   old lane withdrew the inputs into the hold, the craft from station storage was then refused without a line, and
   the desk sold the gas in its hold. A quote without the inputs orders nothing; a refusal is said and waited out;
   a base at its target cracks nothing; the feedstock is never pulled out of faction storage for sale.
2. haul._pick_hub_upkeep: the central depot's buy path keeps the lane's cash brake (under the treasury floor only
   fuel cells are bought); it had no treasury check.
3. bursar: the two desk worlds are served stale while one thread reloads them.
Invented ids only; no game command, no door.

USAGE: python3 -B scripts/tests/test_fleet_fuel_trickle.py
"""
import ast
import inspect
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "game" / "fleet"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import bursar  # noqa: E402
import haul  # noqa: E402
import worldcache  # noqa: E402
from test_fleet_serve_supply import FAR, HAULER, LB, ST, _db, _empire  # noqa: E402

POLICY = {"craft": {"enabled": True}}


class Desk:
    """A desk's two doors to the game, recorded: raw(action, params, group) and body(answer)."""

    def __init__(self, faction, quote=None, order=None):
        self.faction, self.calls, self.said = dict(faction), [], []
        self.quote = quote if quote is not None else {"have_inputs": True, "have_credits": True, "effective_time_per_run": 0.4}
        self.order = order if order is not None else {"structuredContent": {"details": {"job_id": "job-1"}}}

    def raw(self, action, params=None, group="spacemolt"):
        params = dict(params or {})
        self.calls.append((group, action, params))
        if action == "view":
            return {"structuredContent": {"items": [{"item_id": k, "quantity": v} for k, v in self.faction.items()]}}
        if action == "craft" and params.get("dry_run"):
            return self.quote if "error" in self.quote else {"structuredContent": {"details": dict(self.quote)}}
        if action == "craft":
            return self.order
        return {"error": "unexpected command %s" % action}

    @staticmethod
    def body(answer):
        sc = answer.get("structuredContent") if isinstance(answer, dict) else None
        return sc if isinstance(sc, dict) else {}

    def run(self, stored=None, policy=POLICY, base=LB):
        return bursar.fuel_trickle(self.raw, self.body, base, dict(stored or {}), policy, say=self.said.append, pause=0, fleet_fc=7)

    def crafts(self):
        return [p for g, a, p in self.calls if a == "craft"]


class PlanTests(unittest.TestCase):
    def test_biogas_first_twenty_runs_at_most(self):
        stock = {"crystallized_biogas": 500, "plasma_gas": 900, "hydrogen_gas": 900}
        self.assertEqual(bursar.plan_fuel_trickle(stock, {"fuel_cell": 10}, LB, 2000), ("biogas_fuel_synthesis", 20, "fuel_cell", 2))
        self.assertEqual(bursar.plan_fuel_trickle({"crystallized_biogas": 7}, {}, LB, 2000), ("biogas_fuel_synthesis", 7, "fuel_cell", 2))

    def test_plasma_and_hydrogen_without_biogas(self):
        self.assertEqual(bursar.plan_fuel_trickle({"plasma_gas": 9, "hydrogen_gas": 30}, {}, LB, 2000),
                         ("crack_plasma_fuel_cells", 3, "fuel_cell", 2))

    def test_a_base_at_its_target_makes_no_fuel(self):
        stock = {"crystallized_biogas": 500, "plasma_gas": 900, "hydrogen_gas": 900}
        self.assertIsNone(bursar.plan_fuel_trickle(stock, {"fuel_cell": 2000}, LB, 2000))

    def test_the_central_depot_makes_repair_parts_by_its_own_meters(self):
        stock = {"iron_ore": 100}
        fac = {"fuel_cell": 2000, "steel_plate": 100, "circuit_board": 400}
        self.assertEqual(bursar.plan_fuel_trickle(stock, fac, "node_beta_industrial_station", 2000), ("refine_steel", 20, "steel_plate", 2))
        self.assertIsNone(bursar.plan_fuel_trickle(stock, fac, LB, 2000))
        self.assertIsNone(bursar.plan_fuel_trickle(stock, dict(fac, steel_plate=2000), "node_beta_industrial_station", 2000))


class TrickleTests(unittest.TestCase):
    def test_one_command_from_faction_storage_into_faction_storage_and_no_goods_moved_first(self):
        desk = Desk({"crystallized_biogas": 6361, "fuel_cell": 2})
        made, wait = desk.run()
        self.assertEqual(made, 40)
        self.assertAlmostEqual(wait, 20 * 0.4 * 10.0 + 10.0)            # the job's own time before the desk asks again
        self.assertEqual([a for g, a, p in desk.calls], ["view", "craft", "craft"])
        self.assertEqual([a for g, a, p in desk.calls if a in ("withdraw", "deposit")], [])
        quote, order = desk.crafts()
        self.assertTrue(quote.get("dry_run"))
        self.assertEqual(order, {"recipe_id": "biogas_fuel_synthesis", "quantity": 40, "source": "faction", "deliver_to": "faction"})
        self.assertEqual(len(desk.said), 1)
        self.assertIn("bursar_fuel_trickle 40x fuel_cell (biogas_fuel_synthesis, faction -> faction @ %s, fleet_fc=7)" % LB, desk.said[0])

    def test_the_desks_own_stock_here_goes_first(self):
        desk = Desk({"crystallized_biogas": 6361})
        made, _wait = desk.run(stored={"crystallized_biogas": 12})
        self.assertEqual(made, 24)
        self.assertEqual(desk.crafts()[1], {"recipe_id": "biogas_fuel_synthesis", "quantity": 24, "source": "storage", "deliver_to": "faction"})

    def test_a_quote_without_the_inputs_orders_nothing_and_waits(self):
        desk = Desk({"crystallized_biogas": 50}, quote={"have_inputs": False, "have_credits": True, "message": "You don't currently have all the materials in storage."})
        self.assertEqual(desk.run(), (0, 600.0))
        self.assertEqual(len(desk.crafts()), 1)                          # the quote only
        self.assertIn("bursar_fuel_trickle skip biogas_fuel_synthesis", desk.said[0])
        self.assertIn("materials", desk.said[0])

    def test_a_refused_quote_or_order_is_said_and_waited_out(self):
        desk = Desk({"crystallized_biogas": 50}, quote={"error": "API call failed: skill_required: crafting 3"})
        self.assertEqual(desk.run(policy={"craft": {"enabled": True, "fuel_trickle_retry_s": 900}}), (0, 900.0))
        self.assertEqual(len(desk.crafts()), 1)
        self.assertIn("skill_required", desk.said[0])
        desk = Desk({"crystallized_biogas": 50}, order={"error": "API call failed: cannot_craft: Not enough materials"})
        self.assertEqual(desk.run(), (0, 600.0))
        self.assertIn("bursar_fuel_trickle ERR biogas_fuel_synthesis", desk.said[0])

    def test_a_base_at_its_target_cracks_nothing(self):
        desk = Desk({"crystallized_biogas": 500, "fuel_cell": 2000})
        self.assertEqual(desk.run(), (0, 120.0))
        self.assertEqual(desk.crafts(), [])
        desk = Desk({"crystallized_biogas": 500, "fuel_cell": 60})
        self.assertEqual(desk.run(policy={"craft": {"enabled": True, "fuel_trickle_base_target": 50}}), (0, 120.0))
        self.assertEqual(desk.said, [])

    def test_the_feedstock_is_never_pulled_out_of_faction_storage_for_sale(self):
        self.assertEqual(bursar.fuel_feedstock_kept(POLICY), {"crystallized_biogas"})
        self.assertEqual(bursar.fuel_feedstock_kept({"craft": {"enabled": False}}), set())
        self.assertEqual(bursar.fuel_feedstock_kept({"craft": {"enabled": True, "fuel_trickle_keep": ["gas_x"]}}), {"gas_x"})
        fac = {"crystallized_biogas": 500, "ore_x": 500}
        book = {"crystallized_biogas": {"best_buy": 60, "best_buy_qty": 500}, "ore_x": {"best_buy": 20, "best_buy_qty": 500}}
        free = [i for i, _q in bursar._select_faction_surplus_to_pull(fac, book, set(), 100)]
        kept = [i for i, _q in bursar._select_faction_surplus_to_pull(fac, book, bursar.fuel_feedstock_kept(POLICY), 100)]
        self.assertIn("crystallized_biogas", free)
        self.assertEqual(kept, ["ore_x"])

    def test_main_calls_the_lane_with_names_bound_in_main_and_hides_no_failure(self):
        src = inspect.getsource(bursar.main)
        fn = ast.parse(src).body[0]
        bound = {a.arg for a in fn.args.args} | set(dir(bursar)) | set(dir(__builtins__) if isinstance(__builtins__, dict) is False else __builtins__)
        for node in ast.walk(fn):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                bound.add(node.id)
            elif isinstance(node, (ast.FunctionDef, ast.ExceptHandler)) and getattr(node, "name", None):
                bound.add(node.name)
        calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and getattr(n.func, "id", "") in ("fuel_trickle", "fuel_feedstock_kept")]
        self.assertEqual(sorted(c.func.id for c in calls), ["fuel_feedstock_kept", "fuel_trickle"])
        for c in calls:
            used = {n.id for n in ast.walk(c) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
            self.assertEqual(used - bound, set(), ast.dump(c)[:200])
        self.assertNotIn("fuel_trickle_target", src)
        self.assertIn('say("bursar_fuel_trickle err:', src)                 # a failure of the lane is written, never swallowed
        # One rule for the feedstock: at a lockbox base it joins the desk's reserved set before anything is pulled or
        # planned for sale (the sell planner runs before the trickle in a pass and listed what it was to crack).
        keep = src.index("reserved = set(reserved) | fuel_feedstock_kept(policy)")
        self.assertIn("if base_id in _bursar_active_lockboxes(DATA):", src[keep - 400:keep])
        self.assertLess(keep, src.index("_select_faction_surplus_to_pull("))
        self.assertLess(keep, src.index("plan_bursar_actions("))

    def test_the_sell_planner_lists_no_reserved_feedstock(self):
        book = {"crystallized_biogas": {"best_buy": 60, "best_buy_qty": 500, "best_sell": 90, "best_sell_qty": 100},
                "ore_x": {"best_buy": 90, "best_buy_qty": 50, "best_sell": 110, "best_sell_qty": 50}}
        stored = {"crystallized_biogas": 80, "ore_x": 8}
        vals = {"crystallized_biogas": 80, "ore_x": 100}
        sells = lambda reserved: {a[1] for a in bursar.plan_bursar_actions(book, stored, [], {}, reserved, vals, 80000, bursar.DEFAULT_POLICY)
                                  if a[0].startswith("sell_")}
        self.assertIn("crystallized_biogas", sells(set()))
        self.assertEqual(sells(bursar.fuel_feedstock_kept(POLICY)), {"ore_x"})

    def test_the_live_policy_carries_the_lanes_keys(self):
        craft = json.loads((ROOT / "game" / "bursar-policy.json").read_text(encoding="ascii"))["craft"]
        self.assertGreater(int(craft["fuel_trickle_base_target"]), 0)
        self.assertIn("crystallized_biogas", craft["fuel_trickle_keep"])
        self.assertNotIn("fuel_trickle_target", craft)


class DepotBrakeTests(unittest.TestCase):
    """The central depot (an NPC station with our lockbox) is short of hull patches; the treasury is under its floor."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="depot-brake-")
        self.data = Path(self.tmp.name)
        _db(self.data)
        self.base_map = {ST: ("s_st", "p_st", ST, "voidborn"), LB: ("s_lb", "p_lb", LB, "voidborn"), FAR: ("s_far", "p_far", FAR, "voidborn")}
        self.lanes = {"s_st": ["s_lb"], "s_lb": ["s_st", "s_far"], "s_far": ["s_lb"]}
        self.pol = json.loads(json.dumps(haul.DEFAULT_POLICY))
        self.pol["hub_upkeep_targets"] = {"outpost": {}, "station": {}}
        self.pol["hub_bunker_fuel_targets"] = {"station": 5000}
        self.pol["hub_upkeep_max_unit_price"] = {"hull_patch": 350, "fuel_cell": 130}
        self.pol["hub_upkeep_buy_treasury_floor"] = 500000
        self.pol["central_depot_base"] = LB
        self.pol["central_depot_targets"] = {"hull_patch": 150}
        self.books = [{"base": FAR, "item": "hull_patch", "ask": 300, "ask_qty": 500, "t": 990.0},
                      {"base": FAR, "item": "fuel_cell", "ask": 100, "ask_qty": 500, "t": 990.0}]

    def tearDown(self):
        self.tmp.cleanup()

    def pick(self):
        return haul._pick_hub_upkeep(self.data, HAULER, list(self.books), self.base_map, self.lanes, "s_lb", 200, 20000,
                                     self.pol, set(), now_t=1000.0)

    def test_under_the_floor_the_depot_buys_no_hull_patches(self):
        _empire(self.data, [(ST, "fuel", 5000)], treasury=100000)
        self.assertIsNone(self.pick())

    def test_above_the_floor_it_buys_them_as_before(self):
        _empire(self.data, [(ST, "fuel", 5000)], treasury=900000)
        job = self.pick()
        self.assertIsNotNone(job)
        self.assertEqual((job["item"], job["mode"], job["hub_kind"], job["dest"][2]), ("hull_patch", "buy", "depot", LB), job)

    def test_fuel_cells_are_bought_under_the_floor_as_the_brake_allows(self):
        _empire(self.data, [(ST, "fuel", 5000)], treasury=100000)
        self.pol["central_depot_targets"] = {"fuel_cell": 2000}
        job = self.pick()
        self.assertIsNotNone(job)
        self.assertEqual((job["item"], job["mode"], job["hub_kind"]), ("fuel_cell", "buy", "depot"), job)

    def test_one_rule_for_every_buy_path(self):
        emp = {"faction": {"treasury": 100000}}
        self.assertFalse(haul._upkeep_buy_allowed(self.pol, emp, "hull_patch"))
        self.assertTrue(haul._upkeep_buy_allowed(self.pol, emp, "fuel_cell"))
        self.assertTrue(haul._upkeep_buy_allowed(self.pol, {"faction": {"treasury": 500000}}, "hull_patch"))
        self.assertTrue(haul._upkeep_buy_allowed(self.pol, {}, "hull_patch"))                       # no reading: as before
        self.assertTrue(haul._upkeep_buy_allowed(dict(self.pol, hub_upkeep_buy_treasury_floor=0), emp, "hull_patch"))
        self.assertEqual(inspect.getsource(haul._pick_hub_upkeep).count("_upkeep_buy_allowed("), 2)


class DeskWorldTests(unittest.TestCase):
    """Inside the full worker a reload of these worlds took 35 s and 126 s; every desk waited behind each one."""

    def setUp(self):
        self.seen = []
        self.real = worldcache.cached

        def spy(key, ttl_s, loader, stale_s=0.0, family=None):
            self.seen.append((key[0], stale_s, family))
            return ({}, set(), {}) if key[0] == "bursar_needs" else ({}, {})
        worldcache.cached = spy

    def tearDown(self):
        worldcache.cached = self.real

    def test_needs_and_stock_values_are_served_stale_by_family(self):
        with tempfile.TemporaryDirectory(prefix="desk-worlds-") as tmp:
            bursar.load_needs_and_reserves(Path(tmp), Path(tmp))
            bursar._stock_values(Path(tmp))
        seen = {name: (stale, family) for name, stale, family in self.seen}
        for name in ("bursar_needs", "bursar_stock_values"):
            self.assertIn(name, seen)
            stale, family = seen[name]
            self.assertGreater(stale, 0.0, name)
            self.assertEqual(family[0], name)


if __name__ == "__main__":
    unittest.main()
