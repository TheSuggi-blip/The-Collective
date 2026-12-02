"""Fuel before a hunt (requests ENT-369, Apophis; errors.log ENT-142): game/fleet/fuelplan.py's rules, the notes hunt.py
writes when its sell_at sells no fuel or its tank is short before it sets out, and the dispatcher's rest of that
(route, pilot) at once. No engine, no network."""

import ast
import calendar
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

FLEET = Path(__file__).resolve().parents[2] / "game" / "fleet"
sys.path.insert(0, str(FLEET))
import dispatch          # noqa: E402
import fuelplan          # noqa: E402

LANES = {"a": ["b"], "b": ["a", "c"], "c": ["b", "d"], "d": ["c"]}


class FuelPlanTests(unittest.TestCase):
    def test_the_way_counts_both_legs_and_a_short_tank_is_short(self):
        self.assertEqual(fuelplan.way(LANES, "a", "c"), 2)
        self.assertEqual(fuelplan.way(LANES, "a", "d", "b"), 5)
        self.assertIsNone(fuelplan.way(LANES, "a", "zz"))
        self.assertTrue(fuelplan.fuel_short(4, 5))          # the hunter at GSC-0005 held 4
        self.assertFalse(fuelplan.fuel_short(95, 5))
        self.assertFalse(fuelplan.fuel_short(None, 5))      # an unread tank is not judged

    def test_a_station_that_answered_with_no_fuel_is_passed_over(self):
        stations = {"b": ("pb", "base_b"), "d": ("pd", "base_d")}
        self.assertEqual(fuelplan.nearest_fuel(LANES, "a", stations)[3], "base_b")
        self.assertEqual(fuelplan.nearest_fuel(LANES, "a", stations, skip={"base_b"})[3], "base_d")
        self.assertIsNone(fuelplan.nearest_fuel(LANES, "a", stations, skip={"base_b", "base_d"}))

    def test_a_tank_under_half_after_a_refuel_means_the_station_sold_none(self):
        self.assertTrue(fuelplan.refuelled_short(9, 100))
        self.assertFalse(fuelplan.refuelled_short(95, 100))
        self.assertFalse(fuelplan.refuelled_short(None, 100))

    def test_fuel_stations_reads_the_refuel_service(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "scouting").mkdir()
            (Path(folder) / "scouting" / "levy.json").write_text(json.dumps({"pois": {"p1": {
                "poi": {"id": "p1"}, "base": {"id": "levy_base", "services": ["refuel", "market"]}}}}))
            (Path(folder) / "scouting" / "dry.json").write_text(json.dumps({"pois": {"p2": {
                "poi": {"id": "p2"}, "base": {"id": "dry_base", "services": ["market"]}}}}))
            self.assertEqual(fuelplan.fuel_stations(folder), {"levy": ("p1", "levy_base")})

    def test_fuel_stations_is_read_once_shared_and_each_caller_gets_its_own_dict(self):
        # 2026-12-02: every call read all ~500 scouting files; inside the run host one call took over 30 s
        with tempfile.TemporaryDirectory() as folder:
            scouting = Path(folder) / "scouting"
            scouting.mkdir()
            (scouting / "levy.json").write_text(json.dumps({"pois": {"p1": {
                "poi": {"id": "p1"}, "base": {"id": "levy_base", "services": ["refuel"]}}}}))
            first = fuelplan.fuel_stations(folder)
            first["mine"] = ("px", "mutated")                   # a caller's change stays the caller's
            (scouting / "levy.json").unlink()                   # within the TTL no file is read again
            self.assertEqual(fuelplan.fuel_stations(folder), {"levy": ("p1", "levy_base")})
            self.assertEqual(fuelplan._fuel_stations_uncached(folder), {})
            (Path(folder) / "fleet").mkdir()                    # a station that refuses us: a new key, read at once
            (Path(folder) / "fleet" / "denied_stations.json").write_text(json.dumps({"bases": {"levy_base": time.time()}}))
            (scouting / "levy.json").write_text(json.dumps({"pois": {"p1": {
                "poi": {"id": "p1"}, "base": {"id": "levy_base", "services": ["refuel"]}}}}))
            self.assertEqual(fuelplan.fuel_stations(folder), {})


def row(notes, minutes=12.0, ago=60, route="hunt-far", pilot="d-1"):
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ago - minutes * 60))
    return {"route": route, "pilot": pilot, "kind": "hunt", "started": started, "minutes": minutes, "delta": 0, "notes": notes}


class DispatchRestTests(unittest.TestCase):
    def test_a_hunt_whose_sell_at_sold_no_fuel_rests_for_its_pilot_at_once(self):
        rows = [row([dispatch.NO_FUEL_AT_SELL + " the_levy: tank 9/100"])]
        why = dispatch.stalled_reason("hunt-far", {"kind": "hunt"}, "d-1", rows, time.time())
        self.assertIsNotNone(why)
        self.assertIn("fuel", why)
        self.assertIsNone(dispatch.stalled_reason("hunt-far", {"kind": "hunt"}, "d-2", rows, time.time()))   # another pilot: open

    def test_a_hunt_not_flown_for_fuel_rests_at_once_and_a_plain_run_does_not(self):
        rows = [row(["fuel 4 short for gsc_0005 and on to fuel" + dispatch.FUEL_NOT_FLOWN], minutes=0.5)]
        self.assertIsNotNone(dispatch.stalled_reason("hunt-far", {"kind": "hunt"}, "d-1", rows, time.time()))
        self.assertIsNone(dispatch.stalled_reason("hunt-far", {"kind": "hunt"}, "d-1", [row(["ranch floor kept"])], time.time()))

    def test_the_rest_ends_after_its_time(self):
        rows = [row([dispatch.NO_FUEL_AT_SELL + " the_levy: tank 9/100"], ago=dispatch.STALL_REST + 60)]
        self.assertIsNone(dispatch.stalled_reason("hunt-far", {"kind": "hunt"}, "d-1", rows, time.time()))


def load_fuel_first(world):
    """hunt.py's fuel_first, taken out of its syntax tree, on a stub world: {'here', 'fuel', 'size', 'gives': {base: fuel}}."""
    tree = ast.parse((FLEET / "hunt.py").read_text(encoding="utf-8"))
    found = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "fuel_first"]
    calls = []

    def goal(kind, options):
        calls.append(("goal", options.get("baseId")))
        world["here"] = {"base_b": "b", "base_d": "d"}.get(options.get("baseId"), world["here"])
        world["fuel"] = max(world["fuel"], world["gives"].get(options.get("baseId"), 0))
        return True

    space = {"fuelplan": fuelplan, "dispatch": dispatch, "system_id": "d", "sell_at": ["a", "pa", "base_a"],
             "tank": lambda: (world["fuel"], world["size"]), "ship_system": lambda: world["here"], "say": lambda text: None,
             "goal": goal, "raw": lambda *a, **k: calls.append(("raw",) + a) or {}}
    exec(compile(ast.Module(body=found, type_ignores=[]), "hunt.py", "exec"), space)
    return space["fuel_first"], calls


class FuelFirstTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        game, data = Path(self.folder.name) / "game", Path(self.folder.name) / "data"
        (game / "map").mkdir(parents=True)
        (game / "map" / "galaxy.tsv").write_text("id\tlanes\tjumps_from_home\tflags\na\tb\t0\t\nb\ta,c\t1\t\nc\tb,d\t2\t\nd\tc\t3\t\n")
        (data / "scouting").mkdir(parents=True)
        for system, base in (("b", "base_b"), ("d", "base_d")):
            (data / "scouting" / (system + ".json")).write_text(json.dumps({"pois": {"p": {"poi": {"id": "p" + system}, "base": {"id": base, "services": ["refuel"]}}}}))
        self.game, self.data = str(game), str(data)

    def test_a_tank_that_holds_the_way_sets_out_at_once(self):
        first, calls = load_fuel_first({"here": "a", "fuel": 60, "size": 95, "gives": {}})
        self.assertIsNone(first(self.game, self.data))
        self.assertEqual(calls, [])

    def test_a_short_tank_takes_fuel_at_the_nearest_station_first(self):
        first, calls = load_fuel_first({"here": "a", "fuel": 9, "size": 95, "gives": {"base_b": 95}})
        self.assertIsNone(first(self.game, self.data))
        self.assertEqual(calls[0], ("goal", "base_b"))

    def test_a_station_with_no_fuel_is_passed_over_and_then_the_hunt_is_not_flown(self):
        first, calls = load_fuel_first({"here": "a", "fuel": 9, "size": 95, "gives": {}})   # no station gives fuel (The Levy, 2026-11-22)
        note = first(self.game, self.data)
        self.assertTrue(note.endswith(dispatch.FUEL_NOT_FLOWN), note)
        self.assertEqual([c[1] for c in calls if c[0] == "goal"], ["base_b", "base_d"])

    def test_a_tank_about_full_flies_as_before(self):
        first, calls = load_fuel_first({"here": "a", "fuel": 90, "size": 95, "gives": {}})
        self.assertIsNone(first(self.game, self.data))


class HuntWritesTheNotesTests(unittest.TestCase):
    def test_hunt_py_uses_the_dispatcher_s_own_words(self):
        text = (FLEET / "hunt.py").read_text(encoding="utf-8")
        ast.parse(text)
        self.assertIn("dispatch.NO_FUEL_AT_SELL", text)
        self.assertIn("dispatch.FUEL_NOT_FLOWN", text)
        self.assertIn("fuelplan.fuel_short", text)


    def test_foreign_player_stations_excluded_and_afterburner_fuel_and_refuel_hops(self):
        with tempfile.TemporaryDirectory() as td:
            sc = Path(td) / "scouting"
            sc.mkdir()
            (sc / "pub.json").write_text(json.dumps({"pois": {"p1": {"poi": {"id": "p1"}, "base": {"id": "pub_station", "services": ["refuel"]}}}}))
            (sc / "foreign.json").write_text(json.dumps({"pois": {"p2": {"poi": {"id": "p2"}, "base": {"id": "be5d7fd8ab1ffdee9720b0040d9bd298", "faction_id": "1e5f", "services": ["refuel"]}}}}))
            sts = fuelplan.fuel_stations(td)
            self.assertIn("pub", sts)
            self.assertNotIn("foreign", sts)

        ab_ship = {"max_fuel": 95, "modules": [{"type": "afterburner_iii"}]}
        self.assertGreaterEqual(fuelplan.ship_jump_cost(ab_ship), 8.0)
        self.assertTrue(fuelplan.fuel_short(20, 2, ship=ab_ship))
        self.assertFalse(fuelplan.fuel_short(90, 2, ship=ab_ship))

        # 10-hop chain with mid-way fuel station at s4: 40 fuel cannot reach s10 directly -> hops via s4
        chain = {f"s{i}": [x for x in (f"s{i-1}" if i > 0 else "", f"s{i+1}" if i < 10 else "") if x] for i in range(11)}
        sts_map = {"s4": ("p4", "base_s4"), "s8": ("p8", "base_s8")}
        self.assertIsNone(fuelplan.plan_refuel_hop(chain, "s0", "s10", sts_map, fuel=30, max_fuel=95, ship=ab_ship))
        hop = fuelplan.plan_refuel_hop(chain, "s0", "s10", sts_map, fuel=50, max_fuel=95, ship=ab_ship)
        self.assertIsNotNone(hop)
        self.assertEqual(hop[1], "s4")
        self.assertEqual(fuelplan.route_max_gap(chain, "s0", "s10", sts_map), 4)
        self.assertTrue(fuelplan.can_reach_with_refuels(chain, "s0", "s10", sts_map, ship=ab_ship))
        desert = {f"d{i}": [x for x in (f"d{i-1}" if i > 0 else "", f"d{i+1}" if i < 14 else "") if x] for i in range(15)}
        self.assertEqual(fuelplan.route_max_gap(desert, "d0", "d14", {}), 14)
        self.assertFalse(fuelplan.can_reach_with_refuels(desert, "d0", "d14", {}, ship=ab_ship))



    def test_a_cheap_public_station_is_a_depot_only_with_its_refuel_service_listed(self):
        """2026-12-02: two rival stations showed 1 and 2 cr/u and full tanks with the refuel service down; eleven
        scouts arrived low, took on nothing and asked again every minute."""
        import sqlite3
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "store").mkdir()
            (d / "fleet").mkdir()
            con = sqlite3.connect(d / "store" / "read.db")
            con.execute("CREATE TABLE station_telemetry (base TEXT, system TEXT, public_access INTEGER, is_own INTEGER, "
                        "refuel_price_each INTEGER, fuel INTEGER, services TEXT)")
            con.execute("CREATE TABLE places (system TEXT, poi TEXT, base TEXT, name TEXT, kind TEXT)")
            con.execute("CREATE TABLE systems (id TEXT, stronghold INTEGER)")
            for system, base, services in (("s_ok", "aa" * 16, "crafting,market,refuel,storage"),
                                           ("s_down", "bb" * 16, "marine_training,medical,personnel,salvage_yard"),
                                           ("s_unread", "cc" * 16, None),
                                           ("s_denied", "dd" * 16, "market,refuel")):
                con.execute("INSERT INTO station_telemetry VALUES (?, ?, 1, 0, 1, 54992, ?)", (base, system, services))
                con.execute("INSERT INTO places VALUES (?, ?, ?, 'x', 'station')", (system, "p_" + system, base))
            con.commit()
            con.close()
            (d / "fleet" / "denied_stations.json").write_text(json.dumps({"dd" * 16: {"at": time.time(), "reason": "access denied"}}))
            self.assertEqual(fuelplan.cheap_public_fuel_depots(d), {"s_ok": ("p_s_ok", "aa" * 16)})
            self.assertEqual(fuelplan.preferred_fuel_bases(d), {"s_ok", "aa" * 16})
            self.assertEqual(fuelplan._fuel_stations_uncached(d), {"s_ok": ("p_s_ok", "aa" * 16)})

    def test_weighted_jumpgate_toll_and_circuit_breaker(self):
        import tempfile, json
        # Long normal loop (7 hops: a->b->c->d->e->f->g->h) vs 200cr jumpgate (a->h = 1 hop + 200cr)
        lanes = {
            "a": ["b"], "b": ["a", "c"], "c": ["b", "d"], "d": ["c", "e"],
            "e": ["d", "f"], "f": ["e", "g"], "g": ["f", "h"], "h": ["g"],
        }
        gates = {("a", "h"): 200, ("h", "a"): 200}
        # Saves 6 jumps (720cr) for 200cr toll -> MUST take gate!
        path, hops, toll = fuelplan.weighted_shortest_path(lanes, "a", "h", gates=gates, cr_per_jump=120.0, pilot_credits=2000)
        self.assertEqual(path, ["a", "h"])
        self.assertEqual(hops, 1)
        self.assertEqual(toll, 200)
        # Broke pilot (400cr < 200 + 500 reserve) -> MUST NOT take gate!
        path_b, hops_b, toll_b = fuelplan.weighted_shortest_path(lanes, "a", "h", gates=gates, cr_per_jump=120.0, pilot_credits=400)
        self.assertEqual(hops_b, 7)
        self.assertEqual(toll_b, 0)
        # Toll > max_toll (500) -> MUST NOT take gate!
        path_hi, hops_hi, toll_hi = fuelplan.weighted_shortest_path(lanes, "a", "h", gates={("a", "h"): 2000}, cr_per_jump=120.0, max_toll=500)
        self.assertEqual(hops_hi, 7)
        self.assertEqual(toll_hi, 0)
        # Short detour (a->b->c = 2 hops = 240cr) vs 200cr gate (a->c = 1 hop + 200 = 320cr) -> MUST NOT pay toll!
        path_s, hops_s, toll_s = fuelplan.weighted_shortest_path(lanes, "a", "c", gates={("a", "c"): 200}, cr_per_jump=120.0, pilot_credits=5000)
        self.assertEqual(path_s, ["a", "b", "c"])
        self.assertEqual(toll_s, 0)
        # Circuit breaker: record_gate_block removes gate from load_gates until TTL expires!
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "station").mkdir(parents=True)
            (d / "station" / "map.json").write_text(json.dumps({"gates": [{"from": "miaplacidus", "to": "kochab", "online": True}]}))
            g1 = fuelplan.load_gates(d, now=1000)
            self.assertEqual(g1.get(("miaplacidus", "kochab")), 200)
            fuelplan.record_gate_block(d, "miaplacidus", "kochab", reason="gate_refused", ttl_s=1800, now=1000)
            g2 = fuelplan.load_gates(d, now=1500)
            self.assertNotIn(("miaplacidus", "kochab"), g2)
            fuelplan.update_gate_toll(d, "miaplacidus", "kochab", 150, ok=True, now=2000)
            g3 = fuelplan.load_gates(d, now=2001)
            self.assertEqual(g3.get(("miaplacidus", "kochab")), 150)


class OwnDepotsAndWrecksTests(unittest.TestCase):
    """fuelplan.owned_fuel_depots: a base of ours is a fuel stop only while it can give fuel."""

    def store(self, d, wrecked, fuel=20000, with_stations=True):
        import sqlite3
        (d / "store").mkdir(parents=True)
        con = sqlite3.connect(d / "store" / "read.db")
        con.execute("CREATE TABLE bases (base TEXT, name TEXT, system TEXT, poi TEXT, kind TEXT)")
        con.execute("CREATE TABLE faction_facilities (base TEXT, type TEXT, status TEXT)")
        con.execute("CREATE TABLE faction_storage (base TEXT, item TEXT, units INTEGER)")
        con.execute("INSERT INTO bases VALUES ('b_out', 'Our Outpost', 'far', 'poi_out', 'outpost')")
        con.execute("INSERT INTO faction_facilities VALUES ('b_out', 'faction_fuel_bunker', 'active')")
        con.execute("INSERT INTO faction_storage VALUES ('b_out', 'fuel', ?)", (fuel,))
        if with_stations:
            con.execute("CREATE TABLE stations (name TEXT, system TEXT, wrecked INTEGER)")
            con.execute("INSERT INTO stations VALUES ('Our Outpost', 'far', ?)", (1 if wrecked else 0,))
        con.commit()
        con.close()

    def test_a_wrecked_base_is_no_depot_however_full_its_bunker(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            self.store(d, wrecked=True)
            self.assertEqual(fuelplan.owned_fuel_depots(d, min_fuel=200), {})
            self.assertNotIn("far", fuelplan.fuel_stations(d))

    def test_the_same_base_repaired_is_a_depot_again(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            self.store(d, wrecked=False)
            self.assertEqual(fuelplan.owned_fuel_depots(d, min_fuel=200), {"far": ("poi_out", "b_out")})

    def test_a_store_without_the_station_list_still_names_the_depot(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            self.store(d, wrecked=False, with_stations=False)
            self.assertEqual(fuelplan.owned_fuel_depots(d, min_fuel=200), {"far": ("poi_out", "b_out")})

    def test_when_the_store_names_no_depot_the_file_fallback_is_not_asked(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            self.store(d, wrecked=True)                    # the store answers: none
            (d / "empire").mkdir(parents=True)             # the file knows no wrecks and would name the base
            (d / "empire" / "empire.json").write_text(json.dumps({
                "bases": [{"base": "b_out", "system": "far", "poi": "poi_out", "kind": "outpost"}],
                "facilities": [{"base": "b_out", "type": "faction_fuel_bunker", "status": "active"}],
                "faction_storage": [{"base": "b_out", "item": "fuel", "units": 20000}],
            }), encoding="utf-8")
            self.assertEqual(fuelplan.owned_fuel_depots(d, min_fuel=200), {})

    def test_an_empty_bunker_is_no_depot(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            self.store(d, wrecked=False, fuel=115)
            self.assertEqual(fuelplan.owned_fuel_depots(d, min_fuel=200), {})


if __name__ == "__main__":
    unittest.main()
