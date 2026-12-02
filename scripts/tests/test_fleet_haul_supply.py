#!/usr/bin/env python3
"""haul.py supply lane: our own bases kept supplied and our ships not left stranded at them.

1. A wrecked own base: its repair outranks every fuel job, a 5-unit shortfall is carried (from another own base that
   keeps its own repair bill), and no fuel goes into its bunker before the repair is claimed (it would stay locked).
2. An own base in a system the stronghold set names: supplied (bunker and rescue) while no pirate was read there
   within the quiet hours; skipped again after a pirate reading, or with the policy key off.
3. A ship docked at an own base that gives no fuel (bunker dry, or the base wrecked) whose tank cannot reach the
   nearest working fuel station is a rescue target: nearest and emptiest first, capped per base; a ship whose tank
   reaches fuel is left alone.
4. The network view and the KPI bunker score read the wreck from the view our_stations, never 'thriving'.
Invented ids only; every case builds its own data folder and read.db.
"""
import io
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "game" / "fleet"))

import haul  # noqa: E402

OUR_STATIONS = (
    "CREATE VIEW our_stations AS SELECT st.name AS name, st.kind AS kind, st.system AS system, st.tag AS tag, "
    "st.faction AS faction, st.condition AS condition, st.services AS services, st.wrecked AS wrecked, st.mobile AS mobile, b.base AS base, "
    "b.poi AS poi, b.kind AS base_kind FROM stations st JOIN faction f ON st.tag = f.tag "
    "LEFT JOIN bases b ON b.system = st.system AND b.name = st.name"
)
HAULER = "test-hauler"


def _db(data, bases=(), stations=(), facilities=(), storage=(), ships=(), places=()):
    """A small read.db: our bases, the public station list (with wrecked), facilities, faction storage, ships."""
    (data / "store").mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(data / "store" / "read.db"))
    con.executescript("""
        CREATE TABLE bases (base TEXT, name TEXT, system TEXT, poi TEXT, kind TEXT);
        CREATE TABLE places (system TEXT, poi TEXT, base TEXT, name TEXT, kind TEXT);
        CREATE TABLE stations (name TEXT, kind TEXT, system TEXT, tag TEXT, faction TEXT, condition TEXT, services TEXT, wrecked INTEGER, mobile INTEGER);
        CREATE TABLE faction (tag TEXT);
        CREATE TABLE faction_facilities (base TEXT, system TEXT, name TEXT, type TEXT, status TEXT, rent_per_cycle INTEGER, damaged INTEGER);
        CREATE TABLE faction_storage (base TEXT, item TEXT, units INTEGER);
        CREATE TABLE ships (pilot TEXT, system TEXT, poi TEXT, docked INTEGER, base TEXT, fuel INTEGER, max_fuel INTEGER, status TEXT);
        CREATE TABLE observations (kind TEXT, subject TEXT, t REAL);
        CREATE TABLE public_battles (system TEXT, category TEXT, t REAL);
        INSERT INTO faction VALUES ('TST');
    """)
    con.execute(OUR_STATIONS)
    con.executemany("INSERT INTO bases VALUES (?, ?, ?, ?, ?)", bases)
    con.executemany("INSERT INTO places VALUES (?, ?, ?, ?, ?)", places)
    con.executemany("INSERT INTO stations VALUES (?, ?, ?, ?, '', ?, '', ?, 0)", stations)
    con.executemany("INSERT INTO faction_facilities VALUES (?, ?, ?, ?, 'active', 0, ?)", facilities)
    con.executemany("INSERT INTO faction_storage VALUES (?, ?, ?)", storage)
    con.executemany("INSERT INTO ships VALUES (?, ?, ?, ?, ?, ?, ?, 'connected')", ships)
    con.commit()
    con.close()


def _empire(data, storage, bunkers):
    (data / "empire").mkdir(parents=True, exist_ok=True)
    (data / "stock").mkdir(parents=True, exist_ok=True)
    (data / "stock" / "storage.json").write_text(json.dumps({"pilots": {}}), encoding="ascii")
    (data / "empire" / "empire.json").write_text(json.dumps({
        "members": [{"pilot": HAULER, "role": "Officer"}],
        "facilities": [{"base": b, "type": "faction_fuel_bunker", "status": "active"} for b in bunkers],
        "faction_storage": [{"base": b, "item": i, "units": u} for b, i, u in storage],
    }), encoding="ascii")


class WreckRepairFirstTests(unittest.TestCase):
    """A wrecked outpost lacking 5 circuit boards, its bunker 40% full (locked), and a station short of fuel cells."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="haul-supply-wreck-")
        self.data = Path(self.tmp.name)
        _db(self.data,
            bases=[("op_wreck", "Op Wreck", "s_w", "p_w", "outpost"), ("op_good", "Op Good", "s_g", "p_g", "outpost"),
                   ("st_own", "St Own", "s_st", "p_st", "station")],
            stations=[("Op Wreck", "outpost", "s_w", "TST", "thriving", 1), ("Op Good", "outpost", "s_g", "TST", "thriving", 0),
                      ("St Own", "station", "s_st", "TST", "thriving", 0)],
            facilities=[("op_wreck", "s_w", "Bunker", "faction_fuel_bunker", 0), ("op_good", "s_g", "Bunker", "faction_fuel_bunker", 0),
                        ("st_own", "s_st", "Lockbox", "faction_lockbox", 0)])
        self.storage = [
            ("op_wreck", "fuel", 20000), ("op_wreck", "circuit_board", 40), ("op_wreck", "steel_plate", 200),
            ("op_good", "fuel", 50000), ("op_good", "circuit_board", 50), ("op_good", "steel_plate", 300),
            ("st_own", "fuel_cell", 100), ("st_own", "steel_plate", 900), ("st_own", "circuit_board", 40), ("st_own", "flex_polymer", 200),
            ("npc_hub", "fuel_cell", 500),
        ]
        _empire(self.data, self.storage, ["op_wreck", "op_good"])
        self.base_map = {
            "op_wreck": ("s_w", "p_w", "op_wreck", ""), "op_good": ("s_g", "p_g", "op_good", ""),
            "st_own": ("s_st", "p_st", "st_own", "voidborn"), "npc_hub": ("s_n", "p_n", "npc_hub", "voidborn"),
        }
        self.lanes = {"s_w": ["s_n", "s_g"], "s_n": ["s_w", "s_st"], "s_g": ["s_w"], "s_st": ["s_n"]}
        self.pol = json.loads(json.dumps(haul.DEFAULT_POLICY))

    def tearDown(self):
        self.tmp.cleanup()

    def pick(self, claimed):
        return haul._pick_hub_upkeep(self.data, HAULER, [], self.base_map, self.lanes, "s_w", 200, 20000, self.pol, set(claimed))

    def test_wreck_repair_outranks_fuel_and_carries_a_five_unit_shortfall_from_another_own_base(self):
        job = self.pick(())
        self.assertIsNotNone(job)
        self.assertEqual((job["item"], job["dest"][2]), ("circuit_board", "op_wreck"), job)
        self.assertEqual(job["origin"][2], "op_good")      # the only source: another own base, keeping its 45
        self.assertEqual(job["qty"], 5)
        self.assertEqual(job["source_target"], "faction")

    def test_no_fuel_into_a_wrecked_bunker_before_its_repair_is_claimed(self):
        # The good outpost keeps its own bill: 48 boards leave 3 spare, under the 5-unit lot -> no repair source at all.
        _empire(self.data, [r if r[:2] != ("op_good", "circuit_board") else ("op_good", "circuit_board", 48) for r in self.storage],
                ["op_wreck", "op_good"])
        claimed, seen = set(), []
        for _ in range(14):
            job = self.pick(claimed)
            if job is None:
                break
            seen.append((job["dest"][2], job["item"], bool(job.get("bunker_fill"))))
            claimed.add(job["job_key"])
        self.assertNotIn(("op_wreck", "fuel_cell", True), seen, seen)
        # Once the repair job is claimed the bunker may be filled again.
        claimed, seen2 = {"upkeep:op_wreck:circuit_board"}, []
        for _ in range(14):
            job = self.pick(claimed)
            if job is None:
                break
            seen2.append((job["dest"][2], job["item"], bool(job.get("bunker_fill"))))
            claimed.add(job["job_key"])
        self.assertIn(("op_wreck", "fuel_cell", True), seen2, seen2)


class OwnHubInStrongholdSystemTests(unittest.TestCase):
    """Our outpost shares its system with a pirate stronghold station; its bunker is dry and a ship sits there empty."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="haul-supply-sh-")
        self.data = Path(self.tmp.name)
        _db(self.data,
            bases=[("op_sh", "Op Sh", "s_f", "p_f", "outpost")],
            places=[("s_f", "p_f", "op_sh", "Op Sh", "station"), ("s_f", "p_pir", "pirate_st", "Pirate Stronghold", "station")],
            stations=[("Op Sh", "outpost", "s_f", "TST", "thriving", 0), ("Pirate Stronghold", "station", "s_f", "", "thriving", 0)],
            facilities=[("op_sh", "s_f", "Bunker", "faction_fuel_bunker", 0)],
            storage=[("op_sh", "fuel", 0), ("npc_hub", "fuel_cell", 500)],
            ships=[("test-scout-sh", "s_f", "p_f", 1, "op_sh", 0, 100)])
        _empire(self.data, [("op_sh", "fuel", 0), ("npc_hub", "fuel_cell", 500)], ["op_sh"])
        self.base_map = {"op_sh": ("s_f", "p_f", "op_sh", ""), "npc_hub": ("s_n", "p_n", "npc_hub", "voidborn")}
        self.lanes = {"s_n": ["s_f"], "s_f": ["s_n"]}
        self.pol = json.loads(json.dumps(haul.DEFAULT_POLICY))
        self.pol.update({"fuel_rescue_enabled": True, "fuel_rescue_max_fuel": 2, "fuel_rescue_max_jumps": 10, "fuel_rescue_cells": 5})

    def tearDown(self):
        self.tmp.cleanup()

    def picks(self, pol=None):
        pol = pol or self.pol
        sh = haul._load_stronghold_bases_uncached(self.data)
        self.assertIn("s_f", sh)
        upk = haul._pick_hub_upkeep(self.data, HAULER, [], self.base_map, self.lanes, "s_n", 200, 20000, pol, set(), exclude_bases=sh)
        resc = haul._pick_fuel_rescue(self.data, HAULER, [], self.base_map, self.lanes, "s_n", 200, 20000, pol, set(), exclude_bases=sh)
        return upk, resc

    def test_quiet_own_hub_in_stronghold_system_is_supplied_and_its_docked_ship_rescued(self):
        upk, resc = self.picks()
        self.assertIsNotNone(upk)
        self.assertEqual((upk["dest"][2], upk["item"], upk["bunker_fill"]), ("op_sh", "fuel_cell", True))
        self.assertIsNotNone(resc)
        self.assertEqual((resc["target_pilot"], resc["dest"][2]), ("test-scout-sh", "op_sh"))

    def test_a_pirate_reading_or_the_key_off_keeps_it_skipped(self):
        off = dict(self.pol, supply_own_hubs_in_stronghold_systems=False)
        self.assertEqual(self.picks(off), (None, None))
        con = sqlite3.connect(str(self.data / "store" / "read.db"))
        con.execute("INSERT INTO public_battles VALUES ('s_f', 'pirate', ?)", (time.time() - 3 * 3600,))
        con.commit()
        con.close()
        self.assertEqual(self.picks(), (None, None))


class StrandedDockedRescueTests(unittest.TestCase):
    """Scouts docked at a dry outpost and at a wrecked one, the nearest working fuel 9-10 jumps away."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="haul-supply-stuck-")
        self.data = Path(self.tmp.name)
        chain = ["s_w2", "c1", "c2", "c3", "c4", "c5", "c6", "c7", "c8", "s_ok"]
        self.lanes = {"s_hub": ["s_d"], "s_d": ["s_hub", "s_w2"]}
        for i, s in enumerate(chain):
            nb = ([chain[i - 1]] if i else ["s_d"]) + ([chain[i + 1]] if i + 1 < len(chain) else [])
            self.lanes[s] = nb
        _db(self.data,
            bases=[("op_dry", "Op Dry", "s_d", "p_d", "outpost"), ("op_wreck2", "Op Wreck Two", "s_w2", "p_w2", "outpost"),
                   ("op_ok", "Op Ok", "s_ok", "p_ok", "outpost")],
            stations=[("Op Dry", "outpost", "s_d", "TST", "thriving", 0), ("Op Wreck Two", "outpost", "s_w2", "TST", "thriving", 1),
                      ("Op Ok", "outpost", "s_ok", "TST", "thriving", 0)],
            facilities=[("op_dry", "s_d", "Bunker", "faction_fuel_bunker", 0), ("op_wreck2", "s_w2", "Bunker", "faction_fuel_bunker", 0),
                        ("op_ok", "s_ok", "Bunker", "faction_fuel_bunker", 0)],
            storage=[("op_dry", "fuel", 0), ("op_wreck2", "fuel", 20000), ("op_ok", "fuel", 50000), ("npc_hub", "fuel_cell", 500)],
            ships=[("test-scout-a", "s_d", "p_d", 1, "op_dry", 20, 100), ("test-scout-b", "s_d", "p_d", 1, "op_dry", 90, 100),
                   ("test-scout-c", "s_w2", "p_w2", 1, "op_wreck2", 15, 100), ("test-scout-d", "s_d", "p_d", 1, "op_dry", 10, 100),
                   ("test-scout-e", "s_d", "p_d", 1, "op_dry", 25, 100)])
        _empire(self.data, [("op_dry", "fuel", 0), ("op_wreck2", "fuel", 20000), ("op_ok", "fuel", 50000)], ["op_dry", "op_wreck2", "op_ok"])
        self.base_map = {"op_dry": ("s_d", "p_d", "op_dry", ""), "op_wreck2": ("s_w2", "p_w2", "op_wreck2", ""),
                         "op_ok": ("s_ok", "p_ok", "op_ok", ""), "npc_hub": ("s_hub", "p_hub", "npc_hub", "voidborn")}
        self.pol = {"fuel_rescue_enabled": True, "fuel_rescue_max_fuel": 2, "fuel_rescue_max_jumps": 12, "fuel_rescue_cells": 5,
                    "fuel_rescue_max_cell_price": 150, "fuel_rescue_stranded_max_per_base": 2}

    def tearDown(self):
        self.tmp.cleanup()

    def pick(self, claimed):
        return haul._pick_fuel_rescue(self.data, HAULER, [], self.base_map, self.lanes, "s_hub", 200, 20000, self.pol, set(claimed))

    def test_docked_ships_that_cannot_reach_fuel_are_rescued_nearest_emptiest_first_capped_per_base(self):
        r1 = self.pick(())
        self.assertIsNotNone(r1)
        self.assertEqual((r1["mode"], r1["target_pilot"], r1["dest"][2]), ("gift_cells", "test-scout-d", "op_dry"))
        r2 = self.pick({"rescue:test-scout-d"})
        self.assertEqual(r2["target_pilot"], "test-scout-a")
        # Two rescues already stand at the dry outpost (cap 2): the next goes to the ship docked at the wrecked one.
        r3 = self.pick({"rescue:test-scout-d", "rescue:test-scout-a"})
        self.assertEqual((r3["target_pilot"], r3["dest"][2]), ("test-scout-c", "op_wreck2"))
        # A tank that reaches the nearest working fuel (90 of 100, 10 jumps) is never a target.
        r4 = self.pick({"rescue:test-scout-d", "rescue:test-scout-a", "rescue:test-scout-c", "rescue:test-scout-e"})
        self.assertIsNone(r4)


class WreckTelemetryTests(unittest.TestCase):
    def test_network_prints_a_wrecked_own_base_wrecked_and_the_bunker_score_counts_it_empty(self):
        import kpi_engine
        import network_ctrl
        with tempfile.TemporaryDirectory(prefix="haul-supply-tel-") as td:
            data = Path(td)
            _db(data,
                bases=[("op_wreck", "Op Wreck", "s_w", "p_w", "outpost")],
                stations=[("Op Wreck", "outpost", "s_w", "TST", "thriving", 1)],
                facilities=[("op_wreck", "s_w", "Bunker", "faction_fuel_bunker", 0), ("op_wreck", "s_w", "Desk", "recruitment_desk", 1)],
                storage=[("op_wreck", "fuel", 20000), ("op_wreck", "circuit_board", 25), ("op_wreck", "steel_plate", 60)])
            con = sqlite3.connect(str(data / "store" / "read.db"))
            cols = ("base TEXT, name TEXT, system TEXT, tag TEXT, faction TEXT, is_own INTEGER, kind TEXT, public_access INTEGER, "
                    "refuel_price_each INTEGER, repair_price_per_hull INTEGER, market_fee_bps INTEGER, fuel INTEGER, max_fuel INTEGER, "
                    "hull INTEGER, max_hull INTEGER, shield INTEGER, max_shield INTEGER, condition TEXT, satisfaction_pct INTEGER, "
                    "satisfied_count INTEGER, total_service_infra INTEGER, power_draw INTEGER, power_supply INTEGER, life_demand INTEGER, "
                    "life_supply INTEGER, dining_points INTEGER, leisure_points INTEGER, appeal INTEGER, tourism_revenue INTEGER, "
                    "services TEXT, gate_json TEXT, t INTEGER")
            con.execute("CREATE TABLE station_telemetry (%s)" % cols)
            con.execute("INSERT INTO station_telemetry (base, name, system, tag, is_own, kind, condition, t) "
                        "VALUES ('op_wreck', 'Op Wreck', 's_w', 'TST', 1, 'outpost', 'thriving', ?)", (int(time.time()),))
            con.commit()
            out = io.StringIO()
            with redirect_stdout(out):
                text = network_ctrl.cmd_network(data_dir=str(data), repo_root=str(ROOT), include_rivals=False)
            own = [ln for ln in text.splitlines() if "Op Wreck" in ln]
            self.assertTrue(own, text)
            self.assertFalse(any("cond=thriving" in ln for ln in own), own)
            self.assertTrue(any("WRECKED" in ln for ln in own), own)
            self.assertTrue(any("circuit_board 25" in ln for ln in own), own)
            infra = kpi_engine._compute_bunker_and_supply_sla(con, data)
            con.close()
            self.assertEqual([(b["base"], b["pct"]) for b in infra["bunkers"]], [("op_wreck", 0.0)])


if __name__ == "__main__":
    unittest.main()
