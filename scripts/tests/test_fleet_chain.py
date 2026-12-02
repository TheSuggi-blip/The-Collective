"""game/fleet/chain.py: the value chain walks the eight stages in order and names the rate-limiting stage. A healthy chain
reads OK everywhere; the 2026-11-30 case (haulers assigned nowhere, only docked watches, lockbox stock growing, the base
tank empty) names stage 3 Move; an empty base fuel store starves Serve and points upstream to Move; goods listed without
outside cash block Sell; a store without its tables says `not measured` and does not fail; hive.py chain and the MCP
tool fleet (view=chain) only read. A disposable store and data folder; no engine, no network."""

import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

os.environ.setdefault("FLEET_TAXES", os.devnull)   # no test reads the fleet's own tax record

ROOT = Path(__file__).resolve().parents[2]
FLEET = ROOT / "game" / "fleet"
sys.path.insert(0, str(FLEET))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


chain = load("chain_under_test", FLEET / "chain.py")

NOW = 1_800_000_000
WINGS = ("7A", "7B", "3A", "3B", "3C", "3D", "3E", "2A-2B", "6A", "6C", "5A", "5B", "4A", "4B", "4C", "6B", "1A-1C")
PER_WING = 4                                        # ships a wing of the test fleet has
KPIS = {"7A": ("Systems Scanned / h", "150.0/h"), "7B": ("Surveys & Scans / h", "120.0/h"),
        "3A": ("Value / h", "+50,000 cr/h"), "3B": ("Value / h", "+50,000 cr/h"), "3C": ("Value / h", "+50,000 cr/h"),
        "3D": ("Value / h", "+50,000 cr/h"), "3E": ("Value / h", "+50,000 cr/h"), "2A-2B": ("Loot / h", "+20,000 cr/h"),
        "5A": ("Crafted Value / h", "+10,000 cr/h"), "5B": ("Workshop Output / h", "+5,000 cr/h"),
        "6B": ("Revenue / h", "+15,000 cr/h"), "8A": ("Live Appeal", "40 / 47")}
SCHEMA = """
CREATE TABLE wing_kpis (win TEXT, wing_id TEXT, name TEXT, division TEXT, pillar TEXT, responsibility_center TEXT,
  ships INTEGER, working INTEGER, idle INTEGER, idle_pct REAL, fuel_h REAL, rof REAL, health_pct REAL, status TEXT,
  staged INTEGER, kpis_json TEXT, t INTEGER, src TEXT);
CREATE TABLE ships (pilot TEXT, member TEXT, division TEXT, role TEXT, docked INTEGER, base TEXT, fuel INTEGER,
  max_fuel INTEGER, flies TEXT, activity TEXT, t INTEGER);
CREATE TABLE runs (pilot TEXT, route TEXT, kind TEXT, started TEXT, t INTEGER, minutes REAL, credits REAL,
  one_time REAL, readable INTEGER, row TEXT);
CREATE TABLE faction_storage (base TEXT, base_name TEXT, item TEXT, units INTEGER, t INTEGER, src TEXT);
CREATE TABLE holdings (pilot TEXT, member TEXT, place TEXT, item TEXT, units INTEGER, t INTEGER, src TEXT);
CREATE TABLE bases (base TEXT, name TEXT, system TEXT, poi TEXT, kind TEXT, t INTEGER, src TEXT);
CREATE TABLE items (id TEXT, name TEXT, category TEXT, base_value REAL);
CREATE TABLE faction_facilities (base TEXT, type TEXT, status TEXT);
CREATE TABLE cltv_sell_orders (pilot TEXT, base TEXT, item TEXT, qty INTEGER, price REAL, value_cr REAL, t INTEGER, src TEXT);
CREATE TABLE supply_status (chain TEXT, status TEXT);
CREATE TABLE stock_hour (hour INTEGER, division TEXT, item TEXT, units INTEGER, t INTEGER);
CREATE TABLE station_telemetry (base TEXT, name TEXT, kind TEXT, is_own INTEGER, fuel INTEGER, max_fuel INTEGER,
  condition TEXT, hull INTEGER, max_hull INTEGER, satisfied_count INTEGER, total_service_infra INTEGER, t INTEGER);
CREATE TABLE station_revenue_log (id TEXT, event_type TEXT, t INTEGER, base TEXT, amount REAL);
CREATE TABLE stats_pilot_hour (pilot TEXT, key TEXT, hour INTEGER, value REAL, gain REAL);
CREATE TABLE faction (treasury INTEGER, t INTEGER);
CREATE TABLE stats_money_hour (hour INTEGER, division TEXT, treasury REAL);
CREATE TABLE fields (system TEXT, poi TEXT, resource TEXT, remaining INTEGER, max_remaining INTEGER);
CREATE TABLE herds (system TEXT, poi TEXT, creature TEXT, count INTEGER);
"""


def iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


class Fleet:
    """A small fleet, healthy unless a test changes it: every wing at work, movers moving, stock flowing, bases fuelled."""

    def __init__(self):
        self.working = {w: PER_WING for w in WINGS}
        self.move_note = "supply 50 iron_ore -> remote_station"
        self.lockbox = 2000                          # iron_ore at a station no desk ship is docked at
        self.lockbox_24h_ago = 1500
        self.bunker = 40000                          # fuel in our outpost's bunker
        self.tank = 4000                             # fuel in our station's tank (of 5000)
        self.cash = 100000.0                         # outside cash revenue an hour
        self.listed = 30000.0

    def pilots(self):
        return {"%s-%d" % (w.lower(), i): w for w in WINGS for i in range(PER_WING)}

    def write(self, folder):
        data = Path(folder)
        (data / "store").mkdir(parents=True, exist_ok=True)
        (data / "fleet").mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(data / "store" / "read.db"))
        con.executescript(SCHEMA)
        for win in ("1h", "6h", "24h"):
            for w in WINGS + ("8A",):
                ships = 0 if w == "8A" else PER_WING
                working = 0 if w == "8A" else self.working[w]
                k = KPIS.get(w)
                kp = json.dumps([{"k": k[0], "v": k[1]}] if k else [])
                con.execute("INSERT INTO wing_kpis (win, wing_id, ships, working, idle, kpis_json, t) VALUES (?,?,?,?,?,?,?)",
                            (win, w, ships, working, ships - working, kp, NOW - 300))
        for pilot, w in self.pilots().items():
            desk = w in ("4C", "5A")
            con.execute("INSERT INTO ships (pilot, docked, base, fuel, max_fuel, t) VALUES (?,?,?,?,?,?)",
                        (pilot, 1 if desk else 0, "desk_station" if desk else None, 80, 100, NOW - 60))
            note = [self.move_note] if w in ("6A", "6C") else []
            con.execute("INSERT INTO runs (pilot, route, kind, started, t, minutes, credits, row) VALUES (?,?,?,?,?,?,?,?)",
                        (pilot, "a-route", "haul", iso(NOW - 600), NOW - 300, 5, 0, json.dumps({"notes": note})))
        con.executemany("INSERT INTO items (id, category, base_value) VALUES (?,?,?)",
                        [("iron_ore", "ore", 100), ("steel_plate", "refined", 300)])
        con.executemany("INSERT INTO bases (base, name, kind) VALUES (?,?,?)",
                        [("our_outpost", "Our Outpost", "outpost"), ("our_station", "Our Station", "station")])
        con.execute("INSERT INTO faction_facilities VALUES ('our_outpost', 'fuel_bunker', 'active')")
        con.executemany("INSERT INTO faction_storage (base, item, units) VALUES (?,?,?)",
                        [("remote_station", "iron_ore", self.lockbox), ("desk_station", "iron_ore", 500),
                         ("desk_station", "steel_plate", 100), ("our_outpost", "fuel", self.bunker)])
        con.execute("INSERT INTO holdings (pilot, member, place, item, units) VALUES ('3a-0', 'Mining', 'remote_station', 'iron_ore', 10)")
        con.executemany("INSERT INTO stock_hour (hour, division, item, units) VALUES (?,?,?,?)",
                        [(NOW // 3600 * 3600 - 24 * 3600, "Faction", "iron_ore", self.lockbox_24h_ago),
                         (NOW // 3600 * 3600, "Faction", "iron_ore", self.lockbox)])
        con.execute("INSERT INTO cltv_sell_orders (pilot, base, item, qty, price, value_cr) VALUES ('4c-0', 'desk_station', 'steel_plate', 100, 300, ?)",
                    (self.listed,))
        con.executemany("INSERT INTO supply_status VALUES (?,?)", [("iron", "ok"), ("fuel", "ok")])
        con.executemany("INSERT INTO station_telemetry VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        [("our_station", "Our Station", "station", 1, self.tank, 5000, "thriving", 100, 100, 12, 15, NOW),
                         ("our_outpost", "Our Outpost", "outpost", 1, 0, 0, "thriving", 100, 100, 0, 0, NOW)])
        con.executemany("INSERT INTO station_revenue_log (id, event_type, t, base, amount) VALUES (?,?,?,?,?)",
                        [("a", "faction.tourism_revenue", NOW - 1200, "our_station", 6000),
                         ("b", "faction.station_revenue", NOW - 1200, "our_station", 600)])
        con.execute("INSERT INTO faction VALUES (2000000, ?)", (NOW,))
        con.executemany("INSERT INTO stats_money_hour VALUES (?,?,?)",
                        [(NOW // 3600 * 3600 - 24 * 3600, "Fleet", 1800000), (NOW // 3600 * 3600, "Fleet", 2000000)])
        con.executemany("INSERT INTO fields VALUES (?,?,?,?,?)", [("sys", "belt", "iron_ore", 900, 1000), ("sys", "rock", "iron_ore", 0, 500)])
        con.execute("INSERT INTO herds VALUES ('sys', 'belt', 'grazer', 40)")
        con.commit()
        con.close()
        fleet = {"%dh" % h: {"fleet": {"realized_rev_h": self.cash, "galaxy_median_min": 15.0, "fresh_20m_pct": 70.0}}
                 for h in (1, 6, 24)}
        (data / "fleet" / "kpi_snapshot.json").write_text(json.dumps({"updated_at": NOW - 120, "windows": fleet}), encoding="ascii")
        (data / "fleet" / "upgrade_queue.json").write_text(json.dumps([{"state": "done", "updated_at": NOW - 600}]), encoding="ascii")
        (data / "wallet.py").write_text("FUND_FLOOR = 500000\nTOPUP_FLOOR = 100000\n", encoding="ascii")
        return data


class ChainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fleet-chain-test-")
        self.addCleanup(self.tmp.cleanup)

    def run_chain(self, fleet):
        data = fleet.write(self.tmp.name)
        con = sqlite3.connect("file:%s?mode=ro" % (data / "store" / "read.db"), uri=True)
        self.addCleanup(con.close)
        result = chain.build(con, data, now=NOW, pilot_wing=fleet.pilots(), wallet_path=data / "wallet.py")
        self.lines = chain.render(result)
        return result, {st["n"]: st for st in result["stages"]}

    def test_a_healthy_chain_reads_ok_everywhere_and_names_no_limit(self):
        result, st = self.run_chain(Fleet())
        self.assertEqual({n: s["state"] for n, s in st.items()}, {n: "OK" for n in range(1, 9)}, self.lines)
        self.assertIsNone(result["limit"])
        self.assertEqual(st[3]["figures"]["real_work_ships"], 2 * PER_WING)
        self.assertAlmostEqual(st[5]["figures"]["cash_conversion"][6], 100000.0 / (5 * 50000 + 20000 + 15000))
        self.assertTrue(self.lines[-1].startswith("RATE-LIMITING STAGE: none"))
        self.assertLess(len(self.lines), 60)
        self.assertTrue(all(ord(c) < 128 for line in self.lines for c in line))

    def test_the_haulers_assigned_nowhere_on_docked_watch_make_move_the_limit(self):
        fleet = Fleet()                               # 2026-11-30: haulers idle, lockboxes fill, the base tank runs dry
        fleet.working.update({"6A": 0, "6C": 0})
        fleet.move_note = "docked watch 2m"
        fleet.lockbox, fleet.lockbox_24h_ago = 5000, 1000
        fleet.bunker, fleet.tank = 0, 0
        result, st = self.run_chain(fleet)
        self.assertEqual(st[3]["state"], "IDLE", self.lines)
        self.assertEqual(st[3]["figures"]["real_work_ships"], 0)
        self.assertEqual(st[2]["state"], "BLOCKED")
        self.assertEqual(st[6]["state"], "STARVED")
        self.assertEqual((result["limit"]["n"], result["limit"]["name"]), (3, "Move"))
        self.assertTrue(self.lines[-1].startswith("RATE-LIMITING STAGE: 3 Move -- "), self.lines[-1])

    def test_the_stage_most_stages_name_limits_the_plant_not_the_first_that_is_not_ok(self):
        fleet = Fleet()                               # 2026-12-02: a fifth of the scouts idle AND the movers moving nothing
        fleet.working.update({"7A": PER_WING - 1, "7B": PER_WING - 1, "6A": 0, "6C": 0})
        fleet.move_note = "docked watch 2m"
        fleet.lockbox, fleet.lockbox_24h_ago = 5000, 1000
        fleet.bunker, fleet.tank = 0, 0
        result, st = self.run_chain(fleet)
        self.assertEqual(st[1]["state"], "IDLE", self.lines)            # first in chain order, and not the limit
        self.assertEqual((st[2]["state"], st[3]["state"], st[6]["state"]), ("BLOCKED", "IDLE", "STARVED"))
        self.assertEqual((result["limit"]["n"], result["limit"]["named_by"]), (3, [2, 3, 6]))
        self.assertTrue(self.lines[-1].startswith("RATE-LIMITING STAGE: 3 Move -- 3 stages name it: "), self.lines[-1])

    def test_an_empty_base_fuel_store_starves_serve_and_points_to_move(self):
        fleet = Fleet()
        fleet.bunker = 0
        result, st = self.run_chain(fleet)
        self.assertEqual(st[6]["state"], "STARVED", self.lines)
        self.assertEqual(st[3]["state"], "OK")
        self.assertEqual((result["limit"]["n"], result["limit"]["via"]), (3, 6))
        self.assertIn("6 Serve is STARVED", self.lines[-1])

    def test_goods_listed_without_outside_cash_block_sell(self):
        fleet = Fleet()
        fleet.cash = 0.0
        result, st = self.run_chain(fleet)
        self.assertEqual(st[5]["state"], "BLOCKED", self.lines)
        self.assertEqual(st[5]["figures"]["cash_conversion"][6], 0.0)
        self.assertEqual((result["limit"]["n"], result["limit"]["name"]), (5, "Sell"))

    def test_a_stage_without_a_started_run_is_down(self):
        fleet = Fleet()
        result, st = self.run_chain(fleet)
        con = sqlite3.connect(str(Path(self.tmp.name) / "store" / "read.db"))
        con.execute("UPDATE runs SET started = ?, t = ? WHERE pilot LIKE '5%'", (iso(NOW - 3 * 3600), NOW - 3 * 3600 + 60))
        con.commit()
        con.close()
        con = sqlite3.connect("file:%s?mode=ro" % (Path(self.tmp.name) / "store" / "read.db"), uri=True)
        self.addCleanup(con.close)
        result = chain.build(con, self.tmp.name, now=NOW, pilot_wing=fleet.pilots(), wallet_path=Path(self.tmp.name) / "wallet.py")
        st = {s["n"]: s for s in result["stages"]}
        self.assertEqual(st[4]["state"], "DOWN")
        self.assertEqual(result["limit"]["n"], 4)

    def test_missing_tables_say_not_measured_and_never_fail(self):
        data = Path(self.tmp.name)
        (data / "store").mkdir()
        sqlite3.connect(str(data / "store" / "read.db")).close()
        con = sqlite3.connect("file:%s?mode=ro" % (data / "store" / "read.db"), uri=True)
        self.addCleanup(con.close)
        result = chain.build(con, data, now=NOW, pilot_wing={}, wallet_path=data / "wallet.py")
        self.assertEqual({s["state"] for s in result["stages"]}, {"not measured"})
        self.assertIsNone(result["limit"])
        text = "\n".join(chain.render(result))
        self.assertIn("not measured", text)
        self.assertIn("n/m", text)
        self.assertNotIn(" 0 cr/h", text)
        json.loads(chain.as_json(result))

    def test_a_docked_watch_is_no_work_and_a_job_done_is(self):
        self.assertFalse(chain.is_work(["docked watch 2m"]))
        self.assertFalse(chain.is_work([]))
        self.assertFalse(chain.is_work(["wallet not read", "stop 2 not reached"]))
        self.assertTrue(chain.is_work(["liquidated 30 trade_crystal @ some_station"]))
        self.assertTrue(chain.is_work(["bunker +500 fuel from 5 cells, reserve 3"]))
        self.assertTrue(chain.is_work(["fuel_rescue pumped -> a ship"]))
        self.assertEqual(chain.units_moved(["supply 10 silicon_ore -> x", "cons->self 286 water_ice @ y",
                                            "hub_upkeep bunker +500 fuel -> z", "docked watch 2m"]), 796)

    def test_every_threshold_is_in_the_one_dict(self):
        self.assertEqual(set(chain.THRESHOLDS), {"idle_share_max", "move_recent_minutes", "down_minutes", "dry_fuel_pct",
                                                 "dry_share_max", "backlog_value_min", "tank_empty_pct",
                                                 "venues_stocked_min_pct", "cash_conversion_min", "listed_value_min"})


class DoorTests(unittest.TestCase):
    def test_hive_chain_reads_and_prints_the_limit_last(self):
        with tempfile.TemporaryDirectory(prefix="fleet-chain-door-") as folder:
            data = Fleet().write(folder)
            done = subprocess.run([sys.executable, "-I", "-B", str(FLEET / "hive.py"), "chain", "--data", str(data)],
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr)
            lines = done.stdout.strip().splitlines()
            self.assertTrue(lines[0].startswith("VALUE CHAIN | "))
            self.assertTrue(lines[-1].startswith("RATE-LIMITING STAGE: "))
            done = subprocess.run([sys.executable, "-I", "-B", str(FLEET / "hive.py"), "chain", "--json", "--data", str(data)],
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(len(json.loads(done.stdout)["stages"]), 8)

    def test_the_mcp_tool_fleet_has_the_view_chain_and_only_reads(self):
        server = load("collective_mcp_chain_under_test", FLEET / "collective_mcp.py")
        self.assertEqual(server.TOOLS["fleet"]["plan"]({"view": "chain"}), [("game/fleet/hive.py", ["chain"])])
        self.assertIn("chain", server.TOOLS["fleet"]["args"]["view"]["enum"])
        self.assertIn("view=chain", server.TOOLS["fleet"]["text"])
        self.assertTrue(server.schema("fleet")["annotations"]["readOnlyHint"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
