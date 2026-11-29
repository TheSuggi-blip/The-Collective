"""Unit tests for zero-tick station_telemetry/ranch_status ingestion, 2-sided Bursar orders in store.py,
new MCP connectors (network, kpis, accounting), and 1 cr/u monopoly KPI upgrades in kpi_engine.py.
"""

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "game" / "fleet"))

import collective_mcp as cm
import empire as emp
import kpi_engine as ke
import network_ctrl as nc
import store as st


class TestNetworkTelemetryAndKpis(unittest.TestCase):
    def test_collect_station_telemetry_and_store_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            (data / "empire").mkdir(parents=True)
            (data / "fleet").mkdir(parents=True)

            def fake_see(pilot, group, action, params=None):
                if (group, action) == ("spacemolt_facility", "station_info"):
                    return {
                        "base_id": "own_st_1", "name": "Ridgecrest", "public_access": True,
                        "build_access": "faction", "allow_outsider_facilities": False,
                        "refuel_price_each": 4, "repair_price_per_hull": 2, "market_fee_bps": 100,
                        "auto_buy_fuel": False,
                    }, ""
                if (group, action) == ("spacemolt", "get_base"):
                    if pilot == "IFV Cupola":
                        return {
                            "base": {"id": "own_st_1", "name": "Ridgecrest", "type": "station", "fuel": 8000, "max_fuel": 10000, "hull": 60000, "max_hull": 60000, "shield": 12000, "max_shield": 12000, "armor": 15, "weapon_dps": 0},
                            "condition": {"condition": "struggling", "satisfaction_pct": 73, "satisfied_count": 11, "total_service_infra": 15},
                            "power": {"supply": 40, "current_draw": 12, "efficiency": 1.0},
                            "life_support": {"supply": 60, "demand": 40, "plants": 2},
                            "fuel_price": 4, "dining_points": 9, "leisure_points": 4, "tourism_revenue": 1408592,
                            "services": ["market", "refuel"],
                        }, ""
                    return {
                        "base": {"id": "riv_st_1", "name": "Hex Star", "type": "station", "fuel": 5000, "max_fuel": 10000},
                        "condition": {"condition": "operational", "satisfaction_pct": 97, "satisfied_count": 33, "total_service_infra": 34},
                        "fuel_price": 9, "dining_points": 30, "leisure_points": 19, "tourism_revenue": 225000000,
                        "services": ["market", "refuel", "repair"],
                    }, ""
                if (group, action) == ("spacemolt_facility", "ranch_status"):
                    return {
                        "facility_id": "rn_1", "facility_name": "Atria Corral", "base_id": "own_st_1", "base_name": "Ridgecrest",
                        "species": "grazer", "species_name": "Nebula Grazer", "level": 1, "herd": 20, "capacity": 40,
                        "fed_fraction": 1.0, "range_health": 0.95, "supplies_ok": True, "cull_target": 30,
                        "max_cull_per_cycle": 5, "growth_per_cycle": 2.0, "wild_population": 80,
                        "domestication_reserve": 25, "domestication_active": True, "feed": [], "produces": [],
                    }, ""
                return None, "unused"

            bases = [{"base": "own_st_1", "name": "Ridgecrest", "system": "ridgecrest", "kind": "station"}]
            facs = [{"facility_id": "rn_1", "type": "wildlife_corral", "name": "Atria Corral", "base": "own_st_1", "level": 1}]
            public = [{"name": "Hex Star", "type": "station", "system": "zosma", "tag": "HEXC", "faction": "Hex Corp"}]
            ships = [
                {"name": "IFV Cupola", "status": "connected", "docked": "own_st_1", "system": "ridgecrest"},
                {"name": "IFV Wayland", "status": "connected", "docked": "riv_st_1", "system": "zosma"},
            ]
            doc = emp.collect_station_telemetry(str(data), fake_see, bases, facs, public, ships, pause=0.0, now=1_795_916_000)
            self.assertEqual(doc["own_polled"], 1)
            self.assertEqual(doc["rival_polled"], 1)
            self.assertEqual(doc["ranch_polled"], 1)

            parsed = st.read_station_telemetry(data / "empire" / "station_telemetry.json", {})
            self.assertEqual(len(parsed["station_telemetry"]), 2)
            self.assertEqual(len(parsed["ranch_status"]), 1)
            own_r = [r for r in parsed["station_telemetry"] if r["is_own"] == 1][0]
            riv_r = [r for r in parsed["station_telemetry"] if r["is_own"] == 0][0]
            self.assertEqual(own_r["refuel_price_each"], 4)
            self.assertEqual(own_r["appeal"], 13)
            self.assertEqual(own_r["satisfaction_pct"], 73)
            self.assertEqual(riv_r["refuel_price_each"], 9)
            self.assertEqual(riv_r["appeal"], 49)

    def test_bursar_buy_and_sell_order_tables_aggregate_price_and_value(self):
        with tempfile.TemporaryDirectory() as td:
            p_buy = Path(td) / "bursar_buys.json"
            p_sell = Path(td) / "bursar_sells.json"
            p_buy.write_text(json.dumps({
                "updated_at": 1_795_916_000,
                "entries": {"IFV Cupola": {"rc_1": {"at": 1_795_915_900, "items": {"glintfin_sashimi": 15}, "orders": {"o1": {"item": "glintfin_sashimi", "rem": 15, "price": 157}}}}},
            }), encoding="ascii")
            p_sell.write_text(json.dumps({
                "updated_at": 1_795_916_000,
                "entries": {"MCV Delos": {"sol_1": {"at": 1_795_915_900, "items": {"steel_plate": 10}, "orders": {"s1": {"item": "steel_plate", "rem": 10, "price": 240}}}}},
            }), encoding="ascii")
            buys = st.read_cltv_open_orders(p_buy, {})["cltv_open_orders"]
            sells = st.read_cltv_sell_orders(p_sell, {})["cltv_sell_orders"]
            self.assertEqual(buys[0]["price"], 157)
            self.assertEqual(buys[0]["escrow_cr"], 2355)
            self.assertEqual(sells[0]["price"], 240)
            self.assertEqual(sells[0]["value_cr"], 2400)

    def test_sg_fuel_engine_caps_score_until_public_fuel_reaches_1_cr_u(self):
        with tempfile.TemporaryDirectory() as td:
            conn = sqlite3.connect(":memory:")
            conn.execute("CREATE TABLE station_telemetry (base TEXT, is_own INT, kind TEXT, refuel_price_each INT, gate_json TEXT)")
            conn.execute("INSERT INTO station_telemetry VALUES ('st1', 1, 'station', 4, NULL)")
            _fl_m = {"realized_rev_h": 300000.0, "span_hours": 6.0, "fuel_feedstock_h": 30000.0, "paid_fuel_h": 150000.0, "network_rev_h": 25000.0, "station_upkeep_h": 15000.0, "stranded_zero_fuel": 0}
            windows = {"6h": {"fleet": _fl_m}, "24h": {"fleet": _fl_m}}
            goals_4 = ke.compute_standing_goals(conn, {}, windows, {}, {}, {}, str(ROOT), td)
            fg_4 = [g for g in goals_4 if g["id"] == "SG-FUEL-ENGINE"][0]
            self.assertLessEqual(fg_4["score"], 85.0)
            self.assertIn("pub 4", fg_4["value"])

            # Once public refuel drops to 1 cr/u with <=0.50 cost, APEX unlocks!
            conn.execute("UPDATE station_telemetry SET refuel_price_each = 1 WHERE base = 'st1'")
            goals_1 = ke.compute_standing_goals(conn, {}, windows, {}, {}, {}, str(ROOT), td)
            fg_1 = [g for g in goals_1 if g["id"] == "SG-FUEL-ENGINE"][0]
            self.assertGreaterEqual(fg_1["score"], 120.0)
            self.assertIn("pub 1", fg_1["value"])
            nu = [g for g in goals_1 if g["id"] == "SG-NET-UPSELL"][0]
            self.assertIn("net +10k/h", nu["sub"])
            conn.close()

    def test_collective_mcp_registers_network_kpis_accounting_tools(self):
        for tool in ("network", "kpis", "accounting"):
            self.assertIn(tool, cm.TOOLS)
            self.assertFalse(cm.TOOLS[tool].get("door", False))
            self.assertTrue(cm.TOOLS[tool]["plan"]({}))


if __name__ == "__main__":
    unittest.main()
