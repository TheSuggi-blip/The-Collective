"""game/fleet/census.py: the pirates a read keeps, and the next system of a chained census. No engine, no network.

census.py flies a read when it is loaded, so the test takes the functions it needs
out of the file's syntax tree and runs them alone (the way of test_fleet_hunt.py).
"""

import ast
import json
import os
from pathlib import Path
import tempfile
import time
import unittest


CENSUS = Path(__file__).resolve().parents[2] / "game" / "fleet" / "census.py"


def load(*names):
    tree = ast.parse(CENSUS.read_text(encoding="utf-8"))
    found = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    missing = set(names) - {node.name for node in found}
    if missing:
        raise AssertionError("census.py has no top-level function %s" % ", ".join(sorted(missing)))
    space = {"json": json, "os": os, "time": time, "Path": Path}
    exec(compile(ast.Module(body=found, type_ignores=[]), str(CENSUS), "exec"), space)
    return [space[n] for n in names]


LANES = {                      # a small chart: home - a - b - c - d, and b - e
    "home": ["a"], "a": ["home", "b"], "b": ["a", "c", "e"], "c": ["b", "d"], "d": ["c"], "e": ["b"],
}


class PirateTests(unittest.TestCase):
    def setUp(self):
        (self.pirate_details,) = load("pirate_details")

    def test_each_pirate_keeps_its_name_faction_tier_hull_and_shield(self):
        near = {"pirate_count": 2, "pirates": [
            {"name": "Flinch", "faction": "pirate_korr", "faction_name": "Grand Marshal Korr", "tier": "scout",
             "hull": 85, "max_hull": 85, "shield": 30, "max_shield": 30, "status": "patrolling", "is_boss": False,
             "pirate_id": "abc", "primary_color": "#66717E"},
            {"name": "Breach Scout", "faction": "pirate_korr", "tier": "scout", "hull": 60, "max_hull": 70},
        ]}
        got = self.pirate_details(near)
        self.assertEqual([p["name"] for p in got], ["Flinch", "Breach Scout"])
        self.assertEqual(got[0]["hull"], 85)
        self.assertEqual(got[0]["max_shield"], 30)
        self.assertEqual(got[0]["faction"], "pirate_korr")
        self.assertNotIn("primary_color", got[0])           # what Military reads, not the paint

    def test_no_list_or_a_broken_one_keeps_nothing(self):
        self.assertEqual(self.pirate_details({"pirate_count": 1}), [])
        self.assertEqual(self.pirate_details({"pirates": "x"}), [])
        self.assertEqual(self.pirate_details({"pirates": [None, 3]}), [])


class ScannerTests(unittest.TestCase):
    """A ship that carries a survey scanner surveys each system it reads (scanning XP, hidden places)."""

    def setUp(self):
        (self.scanner_fitted,) = load("scanner_fitted")

    def test_a_survey_scanner_among_the_modules_is_found(self):
        ship = {"modules": [{"kind": "mining", "name": "Mining Laser I", "slot": "utility", "type": "mining_laser_i"},
                            {"kind": "utility", "name": "Survey Scanner I", "slot": "utility", "type": "survey_scanner_i"}]}
        self.assertTrue(self.scanner_fitted(ship))
        self.assertTrue(self.scanner_fitted({"modules": [{"name": "Survey Scanner II"}]}))

    def test_no_scanner_or_a_broken_file_is_no_scanner(self):
        self.assertFalse(self.scanner_fitted({"modules": [{"type": "mining_laser_i"}, {"type": "pulse_laser_i"}]}))
        self.assertFalse(self.scanner_fitted({"modules": [{"type": "ship_scanner_i", "name": "Ship Scanner I"}]}))
        self.assertFalse(self.scanner_fitted({}))
        self.assertFalse(self.scanner_fitted({"modules": "x"}))
        self.assertFalse(self.scanner_fitted(None))


class ChainTests(unittest.TestCase):
    def setUp(self):
        self.jumps, self.next_system = load("jumps", "next_system")
        self.data = Path(tempfile.mkdtemp())
        (self.data / "scouting").mkdir()
        self.now = time.time()

    def read(self, system, minutes_ago):
        path = self.data / "scouting" / (system + ".json")
        path.write_text("{}", encoding="utf-8")
        os.utime(path, (self.now - minutes_ago * 60, self.now - minutes_ago * 60))

    def test_jumps_counts_lanes_up_to_the_reach(self):
        self.assertEqual(self.jumps(LANES, "b", 2), {"b": 0, "a": 1, "c": 1, "e": 1, "home": 2, "d": 2})
        self.assertEqual(self.jumps(LANES, "b", 1), {"b": 0, "a": 1, "c": 1, "e": 1})

    def test_the_nearest_system_due_is_next_and_a_never_read_one_before_a_stale_one_at_the_same_reach(self):
        route = {"systems": ["d", "c", "e"], "every_minutes": 480}
        self.read("c", 600)                                   # stale, one lane away
        # e is never read and one lane away too: never read first
        self.assertEqual(self.next_system(route, "b", LANES, str(self.data), set(), {"b"}, self.now, 2), "e")
        self.read("e", 10)                                    # now fresh
        self.assertEqual(self.next_system(route, "b", LANES, str(self.data), set(), {"b"}, self.now, 2), "c")

    def test_a_system_another_ship_reads_one_read_on_this_run_or_one_out_of_reach_is_not_next(self):
        route = {"systems": ["c", "d", "e"], "every_minutes": 480}
        self.assertEqual(self.next_system(route, "b", LANES, str(self.data), {"c", "e"}, {"b"}, self.now, 2), "d")
        self.assertIsNone(self.next_system(route, "b", LANES, str(self.data), {"c", "e"}, {"b"}, self.now, 1))
        self.assertIsNone(self.next_system(route, "b", LANES, str(self.data), set(), {"b", "c", "d", "e"}, self.now, 2))

    def test_a_fresh_list_and_a_system_off_the_route_give_nothing(self):
        route = {"systems": ["c"], "every_minutes": 480}
        self.read("c", 30)
        self.assertIsNone(self.next_system(route, "b", LANES, str(self.data), set(), {"b"}, self.now, 2))
        self.assertIsNone(self.next_system({"systems": ["e"], "every_minutes": 60}, "zz", LANES, str(self.data), set(), set(), self.now, 2))


class FuelTests(unittest.TestCase):
    """A census never ends where its tank cannot take it on (2026-11-22: a ship read a system without a station
    21 jumps out with 17 fuel and stood two hours in space, every next census refused for fuel). Which stations
    sell fuel: the census files' own reads (services `refuel`); the nearest by the chart's lanes; short by the
    chain's rule (1.5 a jump and 15 over)."""

    def setUp(self):
        self.jumps, self.fuel_stations, self.nearest_fuel, self.fuel_short = load(
            "jumps", "fuel_stations", "nearest_fuel", "fuel_short")
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        (self.data / "scouting").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def scouting(self, system, pois):
        (self.data / "scouting" / (system + ".json")).write_text(json.dumps({"system": {}, "pois": pois}), encoding="utf-8")

    def station(self, poi, base, services):
        return {"poi": {"id": poi, "type": "station", "base_id": base}, "base": {"id": base, "name": "x"}, "services": services}

    def test_a_station_whose_read_lists_refuel_sells_fuel_and_one_without_does_not(self):
        self.scouting("c", {"c_st": self.station("c_st", "base_c", ["market", "refuel", "storage"]),
                            "c_belt": {"poi": {"id": "c_belt", "type": "asteroid_belt"}, "resources": []}})
        self.scouting("d", {"d_st": self.station("d_st", "base_d", ["storage"])})       # a wrecked station: storage only
        self.scouting("e", {"e_belt": {"poi": {"id": "e_belt", "type": "asteroid_belt"}}})
        (self.data / "scouting" / "broken.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.fuel_stations(str(self.data)), {"c": ("c_st", "base_c")})

    def test_no_scouting_folder_gives_no_station(self):
        self.assertEqual(self.fuel_stations(str(self.data / "none")), {})

    def test_the_nearest_station_with_fuel_by_lanes(self):
        stations = {"a": ("a_st", "base_a"), "d": ("d_st", "base_d")}
        self.assertEqual(self.nearest_fuel(LANES, "e", stations), (2, "a", "a_st", "base_a"))
        self.assertEqual(self.nearest_fuel(LANES, "c", stations), (1, "d", "d_st", "base_d"))
        self.assertEqual(self.nearest_fuel(LANES, "d", stations), (0, "d", "d_st", "base_d"))
        self.assertIsNone(self.nearest_fuel(LANES, "e", {}))
        self.assertIsNone(self.nearest_fuel(LANES, "zz", stations))                   # off the chart

    def test_short_by_the_chains_rule_and_an_unread_tank_is_not_judged(self):
        self.assertTrue(self.fuel_short(17, 21))          # the case of 2026-11-22: 21 jumps home on 17
        self.assertFalse(self.fuel_short(95, 21))
        self.assertTrue(self.fuel_short(40, 17))          # 1.5 x 17 + 15 = 40.5
        self.assertFalse(self.fuel_short(41, 17))
        self.assertFalse(self.fuel_short(None, 21))       # the engine gave no fuel: as before, the engine decides
        self.assertFalse(self.fuel_short(17, None))       # no way known: as before


class EndTests(unittest.TestCase):
    """Where a census ends when it docked nowhere (2026-11-23: a scout born far from Central Nexus was refused
    by a foreign station at the system it read, `Access denied`, and was sent home across the galaxy to Central
    Nexus). With --stay it ends at the nearest station that sells fuel; without it, home as before, unless the
    tank is short of home (then the nearest fuel first)."""

    def setUp(self):
        (self.end_stop,) = load("end_stop")

    def test_docked_where_it_read_ends_there(self):
        self.assertEqual(self.end_stop(True, "base_x", False, (1, "d", "d_st", "base_d")), ("stay", None))
        self.assertEqual(self.end_stop(True, "base_x", True, (1, "d", "d_st", "base_d")), ("stay", None))

    def test_stay_and_no_station_docked_ends_at_the_nearest_fuel(self):
        stop = (1, "d", "d_st", "base_d")
        self.assertEqual(self.end_stop(True, None, False, stop), ("fuel", stop))
        self.assertEqual(self.end_stop(True, None, True, stop), ("fuel", stop))

    def test_without_stay_home_unless_short_of_it(self):
        stop = (1, "d", "d_st", "base_d")
        self.assertEqual(self.end_stop(False, None, False, stop), ("home", None))
        self.assertEqual(self.end_stop(False, None, True, stop), ("fuel-home", stop))
        self.assertEqual(self.end_stop(False, "base_x", False, stop), ("home", None))

    def test_no_station_on_the_chart_goes_home(self):
        self.assertEqual(self.end_stop(True, None, False, None), ("home", None))
        self.assertEqual(self.end_stop(False, None, True, None), ("home", None))


class HomeTests(unittest.TestCase):
    """Home is the pilot's own capital (2026-11-23, queue.log ENT-259: a census without --stay sent newborns of
    other empires to Central Nexus, across the galaxy): the live file's `home_base`, placed by the station read
    that lists fuel; Central Nexus when the file names none or no read places it."""

    NEXUS = {"systemId": "nexus_prime", "poiId": "the_core", "baseId": "central_nexus", "refuel": True}
    STATIONS = {"nexus_prime": ("the_core", "central_nexus"), "altais": ("frontier_poi", "frontier_station"),
                "haven": ("haven_poi", "grand_exchange_station")}

    def setUp(self):
        (self.home_of,) = load("home_of")

    def test_the_pilots_own_home_base_where_a_read_places_it(self):
        got = self.home_of({"home_base": "frontier_station"}, self.STATIONS, self.NEXUS)
        self.assertEqual(got, {"systemId": "altais", "poiId": "frontier_poi", "baseId": "frontier_station",
                               "refuel": True})
        self.assertEqual(self.home_of({"home_base": "central_nexus"}, self.STATIONS, self.NEXUS), self.NEXUS)

    def test_no_home_base_an_unread_one_or_a_broken_file_is_central_nexus(self):
        for ship in ({}, {"home_base": ""}, {"home_base": "krynn_war_citadel"}, None, "x", {"home_base": 3}):
            got = self.home_of(ship, self.STATIONS, self.NEXUS)
            self.assertEqual(got, self.NEXUS)
            self.assertIsNot(got, self.NEXUS)                  # a copy: the default is never changed
        self.assertEqual(self.home_of({"home_base": "frontier_station"}, {}, self.NEXUS), self.NEXUS)
        self.assertEqual(self.home_of({"home_base": "frontier_station"}, None, self.NEXUS), self.NEXUS)


class RemoteBookTests(unittest.TestCase):
    """Game 0.728.0: view_market takes base_id, so a docked census reads the books of other stations from afar.
    Which books: those of data/market that are station books, not the one it is docked at, older than the age,
    the stalest first, at most `limit`."""

    def setUp(self):
        (self.stale_books,) = load("stale_books")
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        (self.data / "market").mkdir()
        self.now = time.time()

    def tearDown(self):
        self.tmp.cleanup()

    def book(self, base, minutes_ago, system="s", items=True):
        path = self.data / "market" / (base + ".json")
        body = {"base": base, "system": system, "read_at": "x"}
        if items:
            body["items"] = []
        path.write_text(json.dumps(body), encoding="utf-8")
        os.utime(path, (self.now - minutes_ago * 60, self.now - minutes_ago * 60))

    def test_the_stalest_books_first_and_never_the_station_docked_at(self):
        self.book("here", 500)
        self.book("old", 300, "far")
        self.book("older", 900, "farther")
        self.book("fresh", 10)
        got = self.stale_books(str(self.data), "here", self.now, 8, 3600)
        self.assertEqual(got, [("older", "farther"), ("old", "far")])

    def test_the_limit_holds_and_files_that_are_no_station_book_are_left_out(self):
        for i in range(5):
            self.book("b%d" % i, 100 + i)
        self.book("history", 999)                               # the ledger's files are not books
        (self.data / "market" / "ladders.json").write_text("{}", encoding="utf-8")
        (self.data / "market" / "b9.json.123.tmp").write_text("{}", encoding="utf-8")
        self.book("noitems", 999, items=False)
        got = self.stale_books(str(self.data), "here", self.now, 2, 3600)
        self.assertEqual([b for b, _ in got], ["b4", "b3"])

    def test_no_market_folder_gives_nothing(self):
        self.assertEqual(self.stale_books(str(self.data / "none"), "here", self.now, 8, 3600), [])


class RefuelHopTests(unittest.TestCase):
    """A census leg longer than one tank calls at fuel stations on the way (2026-11-25: 278 census legs were refused
    in two hours, `fuel 95 short ... not flown`, by scouts docked at stations with full tanks, the system farther
    than one tank; fuelplan.plan_refuel_hop picks each stop). [] flies as it stands; None stays refused."""

    LINE = {"s0": ["s1"], "s1": ["s0", "s2"], "s2": ["s1", "s3"], "s3": ["s2", "s4"], "s4": ["s3", "s5"],
            "s5": ["s4", "s6"], "s6": ["s5"]}
    SHIP = {"max_fuel": 45, "modules": []}            # 3 a jump (45 / 45 under the floor of 3), 20 spare

    def setUp(self):
        import sys
        sys.path.insert(0, str(CENSUS.parent))
        import fuelplan
        self.fp = fuelplan
        (self.refuel_hops,) = load("refuel_hops")

    def test_a_tank_that_reaches_flies_with_no_stop(self):
        stations = {"s0": ("p0", "b0")}
        self.assertEqual(self.refuel_hops(self.LINE, "s0", "s2", 2, stations, 45, 45, self.SHIP, self.fp), [])

    def test_a_far_system_is_reached_by_the_stations_between(self):
        stations = {"s0": ("p0", "b0"), "s3": ("p3", "b3"), "s6": ("p6", "b6")}
        ship = {"max_fuel": 30, "modules": []}
        hops = self.refuel_hops(self.LINE, "s0", "s6", 0, stations, 30, 30, ship, self.fp)
        self.assertEqual([h[1] for h in hops], ["s3"])      # 6 x 3 + 20 = 38 over 30; from s3: 3 x 3 + 20 = 29
        self.assertEqual(hops[0], (3, "s3", "p3", "b3"))
        half = self.refuel_hops(self.LINE, "s3", "s6", 0, stations, 10, 30, ship, self.fp)
        self.assertEqual([h[1] for h in half], ["s3"])      # a low tank at a station fills there first

    def test_no_station_between_stays_refused(self):
        stations = {"s0": ("p0", "b0")}
        self.assertIsNone(self.refuel_hops(self.LINE, "s0", "s6", 6, stations, 45, 45, self.SHIP, self.fp))

    def test_off_the_chart_is_refused(self):
        self.assertIsNone(self.refuel_hops(self.LINE, "s0", "zz", 0, {"s0": ("p0", "b0")}, 45, 45, self.SHIP, self.fp))

    def test_the_stops_are_bounded(self):
        line = {"t%d" % i: [n for n in ("t%d" % (i - 1), "t%d" % (i + 1)) if 0 <= int(n[1:]) <= 30] for i in range(31)}
        stations = {"t%d" % i: ("p%d" % i, "b%d" % i) for i in range(0, 31, 5)}
        self.assertIsNone(self.refuel_hops(line, "t0", "t30", 0, stations, 45, 45, self.SHIP, self.fp, limit=2))
        hops = self.refuel_hops(line, "t0", "t30", 0, stations, 45, 45, self.SHIP, self.fp, limit=6)
        self.assertTrue(hops and len(hops) <= 6 and hops[-1][1] != "t0")




class TestSmartStationDockSkip(unittest.TestCase):
    def test_skips_dock_when_fuel_healthy_and_book_fresh(self):
        (sdn,) = load("station_dock_needed")
        now_t = time.time()
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "market").mkdir(parents=True)
            (Path(td) / "missions").mkdir(parents=True)
            (Path(td) / "market" / "b1.json").write_text("{}", encoding="ascii")
            (Path(td) / "missions" / "b1.json").write_text("{}", encoding="ascii")
            self.assertFalse(sdn(td, "b1", {"max_fuel": 100}, 80, now_t=now_t, bursar_claims={}))
            self.assertTrue(sdn(td, "b1", {"max_fuel": 100}, 40, now_t=now_t, bursar_claims={}))
            self.assertTrue(sdn(td, "b_missing", {"max_fuel": 100}, 90, now_t=now_t, bursar_claims={}))


    def test_denied_station_and_player_station_skip(self):
        (sdn,) = load("station_dock_needed")
        now_t = time.time()
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "fleet").mkdir(parents=True)
            (Path(td) / "market").mkdir(parents=True)
            (Path(td) / "fleet" / "denied_stations.json").write_text(
                json.dumps({"locked_priv": {"at": int(now_t)}}), encoding="ascii"
            )
            self.assertFalse(sdn(td, "locked_priv", {"max_fuel": 100}, 20, now_t=now_t, bursar_claims={}))
            pbase = "a" * 32
            (Path(td) / "market" / f"{pbase}.json").write_text("{}", encoding="ascii")
            self.assertFalse(sdn(td, pbase, {"max_fuel": 100}, 70, now_t=now_t, bursar_claims={}))


class OwnBasesAsFuelStopsTests(unittest.TestCase):
    """census.fuel_stations_fast: our tag alone is no fuel (2026-12-01: scouts flew to our own empty and wrecked
    outposts on their last fuel and stayed; more than half of the day's census runs ended short of fuel)."""

    def stops(self, rows):
        import sqlite3
        import sys
        sys.path.insert(0, str(CENSUS.parent))
        import fuelplan
        (fast,) = load("fuel_stations_fast")
        fast.__globals__["fuel_stations"] = fuelplan.fuel_stations
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "store").mkdir(parents=True)
            con = sqlite3.connect(d / "store" / "read.db")
            con.execute("CREATE TABLE places (system TEXT, poi TEXT, base TEXT, name TEXT, kind TEXT)")
            con.execute("CREATE TABLE stations (system TEXT, name TEXT, services TEXT, wrecked INTEGER, condition TEXT, empire TEXT, tag TEXT)")
            con.execute("CREATE TABLE bases (base TEXT, name TEXT, system TEXT, poi TEXT, kind TEXT)")
            con.execute("CREATE TABLE faction_facilities (base TEXT, type TEXT, status TEXT)")
            con.execute("CREATE TABLE faction_storage (base TEXT, item TEXT, units INTEGER)")
            con.execute("INSERT INTO places VALUES ('home', 'p_home', 'home_station', 'Home Station', 'station')")
            con.execute("INSERT INTO stations VALUES ('home', 'Home Station', 'refuel,market', 0, 'thriving', 'voidborn', '')")
            for system, base, fuel, wrecked in rows:
                name = "Outpost " + system
                con.execute("INSERT INTO places VALUES (?, ?, ?, ?, 'station')", (system, "p_" + system, base, name))
                con.execute("INSERT INTO stations VALUES (?, ?, '', ?, 'thriving', '', 'CLTV')", (system, name, wrecked))
                con.execute("INSERT INTO bases VALUES (?, ?, ?, ?, 'outpost')", (base, name, system, "p_" + system))
                con.execute("INSERT INTO faction_facilities VALUES (?, 'faction_fuel_bunker', 'active')", (base,))
                con.execute("INSERT INTO faction_storage VALUES (?, 'fuel', ?)", (base, fuel))
            con.commit()
            con.close()
            return fast(d)

    def test_an_empire_station_is_a_stop_and_our_own_base_only_with_fuel_it_can_give(self):
        out = self.stops([("full", "aa" * 16, 30000, 0), ("dry", "bb" * 16, 0, 0), ("wreck", "cc" * 16, 20000, 1)])
        self.assertIn("home", out)                          # the empire's station
        self.assertEqual(out.get("full"), ("p_full", "aa" * 16))   # ours, stocked and standing
        self.assertNotIn("dry", out)                        # ours, bunker empty
        self.assertNotIn("wreck", out)                      # ours, wrecked: its fuel is locked


class NoRefuelServiceTests(unittest.TestCase):
    """A stop that gave no fuel at a station that lists no refuel service is no fuel stop for 12 hours (2026-12-02:
    two rival stations with cheap fuel on show and the service down held eleven scouts in a loop, 186 of 650
    census runs in an hour); a station that lists the service is not denied for a ship's own cause."""

    BASE = "ee" * 16

    def run_stop(self, fuels, answer, own=()):
        refuel_at, judge = load("refuel_at", "no_refuel_service")
        said, denied, raws = [], [], []
        seq = list(fuels)

        class Clock:
            @staticmethod
            def sleep(_s):
                return None

            @staticmethod
            def time():
                return time.time()

        def raw(action, params=None, group="spacemolt"):
            raws.append(action)
            return answer if action == "get_base" else {}
        with tempfile.TemporaryDirectory() as td:
            g = refuel_at.__globals__
            g.update({"fuel": lambda: seq.pop(0), "goal": lambda kind, options: True, "raw": raw, "say": said.append,
                      "time": Clock, "DATA": Path(td), "own_base_ids": lambda data: set(own),
                      "mark_station_denied": lambda data, base, reason="": denied.append((base, reason)),
                      "save_station": lambda base, sid: (0, 0), "save_remote_books": lambda base: 0})
            after = refuel_at((0, "s_x", "p_x", self.BASE))
        return after, denied, said, raws

    def test_no_fuel_and_no_refuel_service_denies_the_station(self):
        answer = {"base": {"id": self.BASE}, "services": ["marine_training", "medical", "personnel", "salvage_yard"]}
        after, denied, said, raws = self.run_stop([28, 28, 28], answer)
        self.assertEqual(after, 28)
        self.assertEqual(denied, [(self.BASE, "no refuel service (fuel 28 -> 28)")])
        self.assertIn("get_base", raws)
        self.assertTrue(any("lists no refuel service" in line for line in said))

    def test_a_station_that_lists_the_service_is_not_denied(self):
        answer = {"base": {"id": self.BASE}, "services": ["market", "refuel"]}          # an empty wallet, a full tank
        _after, denied, _said, _raws = self.run_stop([28, 28, 28], answer)
        self.assertEqual(denied, [])

    def test_a_tank_that_rose_asks_nothing_and_denies_nothing(self):
        _after, denied, _said, raws = self.run_stop([28, 120], {"base": {"id": self.BASE}, "services": []})
        self.assertEqual(denied, [])
        self.assertNotIn("get_base", raws)

    def test_not_docked_there_another_base_or_a_base_of_ours_is_not_judged(self):
        (judge,) = load("no_refuel_service")
        down = ["medical"]
        self.assertTrue(judge({"base": {"id": self.BASE}, "services": down}, self.BASE))
        self.assertFalse(judge({}, self.BASE))                                          # not docked: no answer
        self.assertFalse(judge({"base": {"id": "ff" * 16}, "services": down}, self.BASE))  # docked elsewhere
        self.assertFalse(judge({"base": {"id": self.BASE}}, self.BASE))                 # no list in the answer
        self.assertFalse(judge({"base": {"id": self.BASE}, "services": down}, self.BASE, own_bases=[self.BASE]))
        _after, denied, _said, _raws = self.run_stop([0, 0, 0], {"base": {"id": self.BASE}, "services": down}, own=[self.BASE])
        self.assertEqual(denied, [])

    def test_own_bases_come_from_the_store_and_a_missing_store_gives_none(self):
        import sqlite3
        (own,) = load("own_base_ids")
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            self.assertEqual(own(d), set())
            (d / "store").mkdir()
            con = sqlite3.connect(d / "store" / "read.db")
            con.execute("CREATE TABLE bases (base TEXT, name TEXT)")
            con.execute("INSERT INTO bases VALUES (?, 'Outpost')", (self.BASE,))
            con.commit()
            con.close()
            self.assertEqual(own(d), {self.BASE})


if __name__ == "__main__":
    unittest.main()
