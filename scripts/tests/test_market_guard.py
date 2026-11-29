#!/usr/bin/env python3
"""Unit tests for open-market anti-manipulation engine (game/fleet/market_guard.py)."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "game" / "fleet"))
import bursar
import haul
import market_guard as mg


class MarketGuardTests(unittest.TestCase):
    def test_vwm_ignores_single_station_spoof_spike_and_cltv_own_orders(self):
        now_t = time.time()
        books = [
            {"base": "sol", "item": "silicon_ore", "bid": 7, "bid_qty": 196000, "t": now_t},
            {"base": "ge", "item": "silicon_ore", "bid": 10, "bid_qty": 8500, "t": now_t},
            {"base": "crimson", "item": "silicon_ore", "bid": 11, "bid_qty": 200, "t": now_t},
            {"base": "exp", "item": "silicon_ore", "bid": 421, "bid_qty": 41, "t": now_t},
            {"base": "crucible", "item": "silicon_ore", "bid": 795, "bid_qty": 200, "t": now_t},
        ]
        # Exclude CLTV's own poisoned order at crucible; VWM MUST stay ~7 cr, NOT 421 or 795 cr!
        vwm = mg.compute_book_vwm_map(books, cltv_buy_keys={("crucible", "silicon_ore")}, now_t=now_t)
        self.assertIn("silicon_ore", vwm)
        self.assertLessEqual(vwm["silicon_ore"]["vwm"], 12.0)

    def test_luld_twap_blocks_flash_pump_but_freely_adapts_to_genuine_multi_hour_shift(self):
        with tempfile.TemporaryDirectory() as td:
            t0 = 1795650000.0
            # Seed oracle at 10 cr across 3 stations
            r0 = mg.update_price_oracle(td, {"silicon_ore": {"vwm": 10.0, "stations": 3, "total_qty": 5000}}, now_t=t0)
            self.assertEqual(r0["silicon_ore"]["fair_price"], 10.0)
            # 5 minutes later, flash pump to 800 cr at 1 station -> LULD MUST clamp hard (< 15 cr)!
            r1 = mg.update_price_oracle(td, {"silicon_ore": {"vwm": 800.0, "stations": 1, "total_qty": 20}}, now_t=t0 + 300)
            self.assertLess(r1["silicon_ore"]["fair_price"], 15.0)
            # Over 12 genuine hours at 50 cr across 4 deep stations -> oracle smoothly tracks upward without static cap!
            cur_t = t0 + 3600
            for _ in range(12):
                r_up = mg.update_price_oracle(td, {"silicon_ore": {"vwm": 50.0, "stations": 4, "total_qty": 5000}}, now_t=cur_t, min_write_interval_s=0)
                cur_t += 3600
            self.assertGreater(r_up["silicon_ore"]["fair_price"], 28.0)

    def test_bait_ask_detector_and_same_station_anti_self_outbid(self):
        # Troll parks 1,000 cr ask on 10 cr ore with 0 local bid -> safe_buy_ceiling caps at ~13 cr, NEVER 765 cr!
        c = mg.safe_buy_ceiling("silicon_ore", local_bid=0, local_ask=1000, fair_val=10.0, max_ratio=0.90)
        self.assertLessEqual(c, 15)
        self.assertGreaterEqual(c, 5)
        # Unanchored item (fair_val=0) with 0 local bid and 1,000 cr ask -> REFUSED (0)!
        self.assertEqual(mg.safe_buy_ceiling("mystery_bait", local_bid=0, local_ask=1000, fair_val=0.0), 0)
        # Same-station anti-self-outbid: trader-79 skips silicon_ore when trader-41 already bids it there!
        book = {"silicon_ore": {"best_buy": 10, "best_buy_qty": 200, "best_sell": 15, "best_sell_qty": 100}}
        pol = json.loads(json.dumps(bursar.DEFAULT_POLICY))
        pol["buy"]["enabled"] = True
        acts = bursar.plan_bursar_actions(
            book, {}, [], {"silicon_ore": 500}, set(), {"silicon_ore": 10.0}, 50000, pol,
            same_station_cltv_buys={"silicon_ore"},
        )
        self.assertFalse(any(a[0] == "buy_create" and a[1] == "silicon_ore" for a in acts))

    def test_mirage_arbitrage_scam_blocked_while_legit_arbitrage_passes(self):
        # EVE Margin-Trading Scam: 10 cr item listed at 500 cr ask + fake 800 cr buy wall -> BLOCKED!
        self.assertTrue(mg.is_mirage_arbitrage_trap("junk_ore", buy_ask=500, sell_bid=800, fair_info={"fair_price": 10.0}))
        # Legitimate regional arbitrage: buy at 14 cr (near 15 cr fair value), sell at 32 cr -> ALLOWED!
        self.assertFalse(mg.is_mirage_arbitrage_trap("hydrogen_gas", buy_ask=14, sell_bid=32, fair_info={"fair_price": 15.0}))
        # Integration check with haul.pick_arbitrage_job
        now_t = time.time()
        base_map = {"a": ("sa", "pa", "a", True), "b": ("sb", "pb", "b", True)}
        lanes = {"sa": ["sb"], "sb": ["sa"]}
        books = [
            {"base": "a", "item": "junk_ore", "ask": 500, "ask_qty": 100, "bid": 10, "bid_qty": 100, "t": now_t},
            {"base": "b", "item": "junk_ore", "ask": 900, "ask_qty": 10, "bid": 800, "bid_qty": 100, "t": now_t},
        ]
        pol = {"policed_only": True, "min_margin_pct": 0.20, "min_total_profit": 500, "min_cr_per_jump": 100, "max_buy_spend_cr": 15000}
        job_scam = haul.pick_arbitrage_job(books, base_map, lanes, "sa", 100, 50000, pol, set(), now_t=now_t, fair_prices={"junk_ore": {"fair_price": 10.0}})
        self.assertIsNone(job_scam)



    def test_sell_side_anti_lowball_blocks_fake_decoy_ask_and_penny_dump(self):
        # Reverse scam: quantum_silk fair value = 2,100 cr; scammer parks 100 cr decoy ask (qty 1) + 80 cr bid!
        floor = mg.safe_sell_floor("quantum_silk", local_bid=80, local_ask=100, fair_val=2100.0)
        self.assertGreaterEqual(floor, 1500)
        fair_map = {"quantum_silk": {"fair_price": 2100.0, "stations": 4}}
        # Bursar MUST NOT dump at 80 cr or undercut 100 cr to 99 cr!
        book = {"quantum_silk": {"best_buy": 80, "best_buy_qty": 500, "best_sell": 100, "best_sell_qty": 1}}
        pol = json.loads(json.dumps(bursar.DEFAULT_POLICY))
        pol["sell"]["instant_hit_bid_ratio"] = 0.60
        acts = bursar.plan_bursar_actions(book, {"quantum_silk": 10}, [], {}, set(), {"quantum_silk": 2100.0}, 50000, pol, fair_price_map=fair_map)
        self.assertFalse(any(a[0] == "sell_bid" for a in acts), acts)
        creates = [a for a in acts if a[0] == "sell_create" and a[1] == "quantum_silk"]
        self.assertEqual(len(creates), 1)
        self.assertGreaterEqual(creates[0][3], 1500)
        # Even with 0 ask + 10 cr bid (and even with 600 units!), Bursar NEVER dumps high-value quantum_silk!
        book2 = {"quantum_silk": {"best_buy": 10, "best_buy_qty": 500, "best_sell": 0, "best_sell_qty": 0}}
        acts2 = bursar.plan_bursar_actions(book2, {"quantum_silk": 600}, [], {}, set(), {"quantum_silk": 2100.0}, 50000, pol, fair_price_map=fair_map)
        self.assertFalse(any(a[0] == "sell_bid" for a in acts2), acts2)
        # Disjoint faction_pull invariant: Bursar does NOT pull quantum_silk from Lockbox if local station only has a lowball 80 cr bid / 100 cr ask!
        picks = bursar._select_faction_surplus_to_pull(
            {"quantum_silk": 20},
            book,
            set(),
            free_hold=80,
            catalog_vals={"quantum_silk": 2100.0},
        )
        self.assertEqual(picks, [])

    def test_non_faction_hunter_lockbox_bridge_routes_via_in_faction_hauler(self):
        import hunt_net
        with tempfile.TemporaryDirectory() as td:
            data = Path(td) / "data"
            (data / "empire").mkdir(parents=True)
            (data / "empire" / "empire.json").write_text(json.dumps({
                "members": [{"name": "drone-1", "role": "Officer"}]
            }), encoding="ascii")
            lbs = {"atria_lockbox", "central_nexus"}
            # In-faction hunter -> direct --deposit faction
            self.assertEqual(hunt_net.hunt_dropoff_args("drone-1", "central_nexus", lbs, data), ["--deposit", "faction"])
            # Outside-faction hunter -> bridged via --gift-to hauler (100% in-faction Officers!)
            self.assertEqual(hunt_net.hunt_dropoff_args("drone-99", "central_nexus", lbs, data), ["--gift-to", "hauler"])
            # Outside-faction hunter at non-lockbox station -> default trader
            self.assertEqual(hunt_net.hunt_dropoff_args("drone-99", "other_station", lbs, data), ["--gift-to", "trader"])



    def test_hybrid_lockbox_routes_safe_hub_to_officer_trader_and_outpost_to_hauler(self):
        import hunt_net
        with tempfile.TemporaryDirectory() as td:
            data = Path(td) / "data"
            (data / "empire").mkdir(parents=True)
            (data / "fleet").mkdir(parents=True)
            (data / "empire" / "empire.json").write_text(json.dumps({
                "members": [
                    {"pilot": "drone-1", "role": "Officer"},
                    {"pilot": "trader-4", "role": "Officer"},
                    {"pilot": "trader-8", "role": "Officer"},
                ],
                "facilities": [
                    {"type": "faction_lockbox", "status": "active", "base": "central_nexus"},
                    {"type": "faction_lockbox", "status": "active", "base": "gsc_0044_outpost"},
                ],
            }), encoding="ascii")
            (data / "fleet" / "receivers.json").write_text(json.dumps({
                "trader": {
                    "*": "trader-4",
                    "central_nexus": "trader-8",
                    "node_beta": "trader-72",
                }
            }), encoding="ascii")
            lbs = {"central_nexus", "node_beta", "gsc_0044_outpost"}
            # 1. Safe Lockbox with explicit Officer Trader -> --gift-to trader (<= 2m local sale or lockbox_push!)
            self.assertEqual(hunt_net.hunt_dropoff_args("drone-99", "central_nexus", lbs, data), ["--gift-to", "trader"])
            # 2. Lawless Outpost (only wildcard '*' matches, NO explicit trader docked there) -> --gift-to hauler!
            self.assertEqual(hunt_net.hunt_dropoff_args("drone-99", "gsc_0044_outpost", lbs, data), ["--gift-to", "hauler"])
            # 3. Safe Lockbox whose receiver is still an outside-faction trader -> --gift-to hauler until Officer arrives!
            self.assertEqual(hunt_net.hunt_dropoff_args("drone-99", "node_beta", lbs, data), ["--gift-to", "hauler"])
            # 4. In-faction Hunter at ANY Lockbox -> direct --deposit faction!
            self.assertEqual(hunt_net.hunt_dropoff_args("drone-1", "gsc_0044_outpost", lbs, data), ["--deposit", "faction"])

    def test_bursar_sync_receivers_prefers_officer_and_claim_prioritizes_lockbox(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as td:
            data = Path(td) / "data"
            repo = Path(td) / "repo"
            (data / "empire").mkdir(parents=True)
            (data / "fleet").mkdir(parents=True)
            (data / "store").mkdir(parents=True)
            (repo / "game").mkdir(parents=True)
            (data / "empire" / "empire.json").write_text(json.dumps({
                "members": [
                    {"pilot": "trader-1", "role": "Officer"},
                    {"pilot": "trader-4", "role": "Officer"},
                ],
                "facilities": [
                    {"type": "faction_lockbox", "status": "active", "base": "central_nexus"},
                    {"type": "faction_lockbox", "status": "active", "base": "the_experiment"},
                ],
            }), encoding="ascii")
            # 1. _sync_bursar_receivers must pick ONLY Officer trader-4 at Lockbox the_experiment (ignoring outside trader-48!)
            now = 1795658000.0
            claims = {
                "the_experiment": {
                    "base": "the_experiment",
                    "pilot": "trader-48",
                    "claimed_at": int(now),
                    "holders": {"trader-48": int(now - 60), "trader-4": int(now)},
                }
            }
            bursar._sync_bursar_receivers(data, claims, now_t=now)
            rec = json.loads((data / "fleet" / "receivers.json").read_text())
            self.assertEqual(rec["trader"]["the_experiment"], "trader-4")
            # 2. Officer trader-1 currently sitting at non-lockbox hub MUST claim central_nexus even though outside trader-72 is already there!
            con = sqlite3.connect(str(data / "store" / "read.db"))
            con.executescript("""
                CREATE TABLE systems (id TEXT, empire TEXT, stronghold INTEGER, police INTEGER);
                CREATE TABLE places (system TEXT, poi TEXT, kind TEXT, name TEXT, base TEXT);
                CREATE TABLE books (base TEXT, item TEXT, bid REAL, bid_qty INTEGER, ask REAL, ask_qty INTEGER, t REAL);
                INSERT INTO systems VALUES ('sys_a', 'solarian', 0, 1), ('sys_b', 'solarian', 0, 1);
                INSERT INTO places VALUES ('sys_a', 'poi_a', 'station', 'Other', 'other_hub'), ('sys_b', 'poi_b', 'station', 'Central', 'central_nexus');
                INSERT INTO books VALUES ('other_hub', 'iron_ore', 5, 100, 7, 100, 1795658000), ('central_nexus', 'iron_ore', 5, 100, 7, 100, 1795658000);
            """)
            con.commit()
            con.close()
            (data / "fleet" / "bursar_claims.json").write_text(json.dumps({
                "central_nexus": {
                    "base": "central_nexus", "system": "sys_b", "poi": "poi_b",
                    "pilot": "trader-72", "claimed_at": int(now), "holders": {"trader-72": int(now)},
                }
            }), encoding="ascii")
            pol = json.loads(json.dumps(bursar.DEFAULT_POLICY))
            pol["max_per_station"] = 1
            pol["exclude_pirates"] = False
            picked = bursar.claim_station(data, repo, "trader-1", {"system": "sys_a", "base": "other_hub", "empire": "solarian"}, pol, now_t=now)
            self.assertIsNotNone(picked)
            self.assertEqual(picked["base"], "central_nexus")



    def test_guarded_bid_price_and_routemaker_best_bids_block_spoof_and_self_buys(self):
        import routemaker
        fair_map = {"lumen_honey_cake": {"fair_price": 2.0, "stations": 4, "total_qty": 10000}}
        # Single-station 78,350 cr spoof MUST be capped near oracle fair value (never 78,350!)
        self.assertLessEqual(mg.guarded_bid_price("lumen_honey_cake", 78350.0, fair_map), 5.0)
        world = {
            "books": {
                "cltv_own_base": {"items": {"silicon_ore": {"bid": 795, "bid_qty": 500}}},
                "spoof_base": {"items": {"silicon_ore": {"bid": 670, "bid_qty": 9}}},
                "real_base": {"items": {"silicon_ore": {"bid": 7, "bid_qty": 50000}}},
            },
            "cltv_buys": {("cltv_own_base", "silicon_ore")},
            "fair_map": {"silicon_ore": {"fair_price": 7.0, "stations": 6, "total_qty": 260000}},
        }
        bids = routemaker.best_bids(world, "silicon_ore")
        # CLTV's own buy order excluded, spoof_base capped from 670 -> 10.5!
        self.assertTrue(all(b[2] != "cltv_own_base" for b in bids), bids)
        self.assertLessEqual(max(b[0] for b in bids), 11.0, bids)



    def test_standing_10_packs_at_3_outposts_and_public_battles_pirate_shield(self):
        import hunt_net, sqlite3
        with tempfile.TemporaryDirectory() as td:
            data = Path(td) / "data"
            (data / "fleet").mkdir(parents=True)
            (data / "store").mkdir(parents=True)
            ships = (
                [{"name": f"sentinel-{i}"} for i in range(1, 20)]
                + [{"name": f"drone-{i}"} for i in range(1, 40)]
            )
            (data / "fleet" / "fleet.json").write_text(json.dumps({"ships": ships}), encoding="ascii")
            # Verify all 10 Command Flagships map cleanly to 4x3, 3x5, 3x7 = 48 unique ships across gsc_0044/atria/felis!
            all_members = []
            sizes = []
            outposts = set()
            for sq_id, op_sys, leader, ns, nd in hunt_net.STANDING_SQUAD_SPECS:
                sq = hunt_net.standing_squad_for_pilot(data, leader, {"packs": {"standing_outpost_squads": True}})
                self.assertIsNotNone(sq)
                self.assertEqual(sq["squad_id"], sq_id)
                self.assertEqual(sq["outpost_system"], op_sys)
                self.assertEqual(len(sq["members"]), 1 + ns + nd)
                sizes.append(sq["size"])
                outposts.add(op_sys)
                all_members.extend(sq["members"])
            self.assertEqual(sorted(sizes), [3, 3, 3, 3, 5, 5, 5, 7, 7, 7])
            self.assertEqual(len(all_members), 48)
            self.assertEqual(len(set(all_members)), 48)
            self.assertEqual(outposts, {"gsc_0044", "atria", "felis"})

    def test_craft_net_live_buywall_overproduction_cap_halts_when_stock_reaches_half_depth(self):
        import craft_net
        world = {
            "recipes": {
                "make_rations": {"id": "make_rations", "inputs": [("water_ice", 1)], "outputs": [("solarian_gourmet_rations", 1)], "facility_only": False},
            },
            "books": {"st1": {"solarian_gourmet_rations": {"bid": 270.0, "bid_qty": 100}, "water_ice": {"bid": 5.0, "ask": 5.0, "ask_qty": 500}}},
            "global_bid": {"solarian_gourmet_rations": (270.0, 100)},
            "item_vals": {"solarian_gourmet_rations": 270.0, "water_ice": 5.0},
            "stock_by_item": {"solarian_gourmet_rations": 60, "water_ice": 200},
            "reserve_items": set(),
            "need_crafts": set(),
            "demand": {"commercial_targets": {"solarian_gourmet_rations": {"cap": 400, "division": "Trade"}}},
        }
        pol = {"max_runs_per_cycle": 10, "trade": {"enabled": True, "min_margin_pct": 0.2, "min_profit_cr": 50, "min_bid_qty": 3, "allow_buy_inputs_docked": False}}
        # Live external bid_qty=100 -> 50% cap = 50; fleet already holds 60 -> MUST NOT overproduce!
        job = craft_net.pick_craft_job("Trade", "st1", {"water_ice": 200}, 50000, world, pol)
        self.assertIsNone(job)
        # Drop stock to 10 (< 50) -> crafts cleanly!
        world["stock_by_item"]["solarian_gourmet_rations"] = 10
        job2 = craft_net.pick_craft_job("Trade", "st1", {"water_ice": 200}, 50000, world, pol)
        self.assertIsNotNone(job2)
        self.assertEqual(job2["makes"], "solarian_gourmet_rations")

    def test_outpost_bunker_dynamic_multi_hauler_surge_5_3_2_1(self):
        import haul, sqlite3, time
        with tempfile.TemporaryDirectory() as td:
            data = Path(td) / "data"
            (data / "store").mkdir(parents=True)
            (data / "stock").mkdir(parents=True)
            (data / "empire").mkdir(parents=True)
            con = sqlite3.connect(data / "store" / "read.db")
            con.execute("CREATE TABLE bases (base TEXT, system TEXT, poi TEXT, kind TEXT)")
            con.execute("CREATE TABLE places (base TEXT, poi TEXT)")
            con.execute("INSERT INTO bases VALUES ('op1', 'atria', 'poi_atria', 'outpost')")
            con.commit(); con.close()
            (data / "stock" / "storage.json").write_text(json.dumps({
                "pilots": {"Faction": {"stations": {
                    "nb": {"fuel_cell": 2000},
                    "op1": {"fuel_cell": 400, "steel_plate": 180, "circuit_board": 45, "hull_patch": 25},
                }}}
            }), encoding="ascii")
            base_map = {
                "nb": ("node_beta", "nb", "nb", "voidborn"),
                "op1": ("atria", "poi_atria", "op1", ""),
            }
            lanes = {"node_beta": ["atria"], "atria": ["node_beta"]}
            pol = haul.load_policy()
            # 1) CRITICAL (0 / 50,000 -> <20%): MUST allow 5 concurrent haulers (slots 0..4), block 6th!
            (data / "empire" / "empire.json").write_text(json.dumps({
                "members": [{"pilot": f"hauler-{i}", "role": "Officer"} for i in range(1, 8)],
                "facilities": [{"type": "faction_fuel_bunker", "status": "active", "base": "op1"}],
                "faction_storage": [{"base": "op1", "item": "fuel", "units": 0}],
            }), encoding="ascii")
            claimed = set()
            for i in range(1, 6):
                j = haul._pick_hub_upkeep(data, f"hauler-{i}", [], base_map, lanes, "node_beta", 200, 20000, pol, claimed)
                self.assertIsNotNone(j, f"slot {i} must be assigned at 0/50k CRITICAL")
                self.assertTrue(j["bunker_fill"])
                claimed.add(j["job_key"])
            self.assertEqual(len(claimed), 5)
            j6 = haul._pick_hub_upkeep(data, "hauler-6", [], base_map, lanes, "node_beta", 200, 20000, pol, claimed)
            self.assertTrue(j6 is None or not j6.get("bunker_fill"))
            # 2) TOP-OFF (44,000 / 50,000 -> 88%): MUST allow exactly 1 hauler, NOT 2!
            (data / "empire" / "empire.json").write_text(json.dumps({
                "members": [{"pilot": f"hauler-{i}", "role": "Officer"} for i in range(1, 8)],
                "facilities": [{"type": "faction_fuel_bunker", "status": "active", "base": "op1"}],
                "faction_storage": [{"base": "op1", "item": "fuel", "units": 44000}],
            }), encoding="ascii")
            j_top1 = haul._pick_hub_upkeep(data, "hauler-1", [], base_map, lanes, "node_beta", 200, 20000, pol, set())
            self.assertIsNotNone(j_top1)
            self.assertTrue(j_top1["bunker_fill"])
            j_top2 = haul._pick_hub_upkeep(data, "hauler-2", [], base_map, lanes, "node_beta", 200, 20000, pol, {j_top1["job_key"]})
            self.assertTrue(j_top2 is None or not j_top2.get("bunker_fill"))



    def test_outpost_repair_bill_guard_triggers_before_wreck_shortfall(self):
        import haul, sqlite3
        with tempfile.TemporaryDirectory() as td:
            data = Path(td) / "data"
            (data / "store").mkdir(parents=True)
            (data / "stock").mkdir(parents=True)
            (data / "empire").mkdir(parents=True)
            con = sqlite3.connect(data / "store" / "read.db")
            con.execute("CREATE TABLE bases (base TEXT, system TEXT, poi TEXT, kind TEXT)")
            con.execute("CREATE TABLE places (base TEXT, poi TEXT)")
            con.execute("INSERT INTO bases VALUES ('op1', 'atria', 'poi_atria', 'outpost')")
            con.commit(); con.close()
            # Bunker FULL (49,000/50,000), fuel_cell stocked (400/400), but steel_plate=175 (<180) & circuit_board=35 (<45)!
            (data / "stock" / "storage.json").write_text(json.dumps({
                "pilots": {"Faction": {"stations": {
                    "nb": {"steel_plate": 1000, "circuit_board": 200},
                    "op1": {"fuel_cell": 400, "steel_plate": 175, "circuit_board": 35, "hull_patch": 35},
                }}}
            }), encoding="ascii")
            (data / "empire" / "empire.json").write_text(json.dumps({
                "members": [{"pilot": "hauler-1", "role": "Officer"}],
                "facilities": [{"type": "faction_fuel_bunker", "status": "active", "base": "op1"}],
                "faction_storage": [{"base": "op1", "item": "fuel", "units": 49000}],
            }), encoding="ascii")
            base_map = {
                "nb": ("node_beta", "nb", "nb", "voidborn"),
                "op1": ("atria", "poi_atria", "op1", ""),
            }
            lanes = {"node_beta": ["atria"], "atria": ["node_beta"]}
            pol = haul.load_policy()
            j = haul._pick_hub_upkeep(data, "hauler-1", [], base_map, lanes, "node_beta", 200, 20000, pol, set())
            self.assertIsNotNone(j)
            self.assertIn(j["item"], ("steel_plate", "circuit_board"))
            self.assertEqual(j["mode"], "transfer")



    def test_node_beta_central_depot_self_flush_and_restock(self):
        import haul, sqlite3
        with tempfile.TemporaryDirectory() as td:
            data = Path(td) / "data"
            (data / "store").mkdir(parents=True)
            (data / "stock").mkdir(parents=True)
            (data / "empire").mkdir(parents=True)
            con = sqlite3.connect(data / "store" / "read.db")
            con.execute("CREATE TABLE bases (base TEXT, system TEXT, poi TEXT, kind TEXT)")
            con.execute("CREATE TABLE places (base TEXT, poi TEXT)")
            con.execute("INSERT INTO bases VALUES ('op1', 'atria', 'poi_atria', 'outpost')")
            con.commit(); con.close()
            (data / "stock" / "storage.json").write_text(json.dumps({
                "pilots": {
                    "Faction": {"stations": {
                        "node_beta_industrial_station": {"fuel_cell": 2000, "steel_plate": 2000, "circuit_board": 5, "hull_patch": 150},
                        "op1": {"fuel_cell": 400, "steel_plate": 260, "circuit_board": 70, "hull_patch": 35},
                    }},
                    "hauler-6": {"stations": {
                        "node_beta_industrial_station": {"circuit_board": 3108},
                    }},
                }
            }), encoding="ascii")
            (data / "empire" / "empire.json").write_text(json.dumps({
                "members": [{"pilot": "hauler-6", "role": "Officer"}],
                "facilities": [{"type": "faction_fuel_bunker", "status": "active", "base": "op1"}],
                "faction_storage": [{"base": "op1", "item": "fuel", "units": 49000}],
            }), encoding="ascii")
            base_map = {
                "node_beta_industrial_station": ("node_beta", "node_beta_industrial_station", "node_beta_industrial_station", "voidborn"),
                "op1": ("atria", "poi_atria", "op1", ""),
            }
            lanes = {"node_beta": ["atria"], "atria": ["node_beta"]}
            pol = haul.load_policy()
            j = haul._pick_hub_upkeep(data, "hauler-6", [], base_map, lanes, "node_beta", 200, 20000, pol, set())
            self.assertIsNotNone(j)
            self.assertEqual(j["hub_kind"], "depot")
            self.assertEqual(j["item"], "circuit_board")
            self.assertEqual(j["source_target"], "self")
            self.assertEqual(j["dest"][2], "node_beta_industrial_station")
            self.assertEqual(j["pickup_hops"], 0)
            self.assertEqual(j["delivery_hops"], 0)



    def test_zero_point_healer_patrol_3pack_always_active_on_tier_s_herds(self):
        import hunt_net
        with tempfile.TemporaryDirectory() as td:
            data = Path(td) / "data"
            (data / "fleet").mkdir(parents=True)
            ships = (
                [{"name": f"sentinel-{i}"} for i in range(1, 20)]
                + [{"name": f"drone-{i}"} for i in range(1, 40)]
            )
            (data / "fleet" / "fleet.json").write_text(json.dumps({"ships": ships}), encoding="ascii")
            (data / "fleet" / "flagships.json").write_text(json.dumps({"Zero Point": {"role": "command"}}), encoding="ascii")
            sq = hunt_net.standing_squad_for_pilot(data, "Zero Point", {"packs": {"standing_outpost_squads": True}})
            self.assertIsNotNone(sq)
            self.assertEqual(sq["squad_id"], "gsc-3b")
            self.assertEqual(sq["size"], 3)
            self.assertEqual(sq["outpost_system"], "gsc_0044")
            world = {
                "adj": {"gsc_0044": {"s1"}, "s1": {"gsc_0044"}},
                "systems": {"gsc_0044": {"empire": "", "stronghold": False}, "s1": {"empire": "", "stronghold": False}},
                "stations_by_sys": {"gsc_0044": [("gsc_0044", "op_poi", "op_base")]},
                "herds": [{"system": "s1", "poi": "p1", "species": "quantum_moth", "role": "grazer", "count": 6}],
                "pirates": set(), "ranch_pois": set(), "ranch_systems": set(),
                "species_hull": {"quantum_moth": 45.0},
                "species_loot_val": {"quantum_moth": 2100.0},
                "bursar_bases": set(), "lockbox_bases": {"op_base"}, "data_dir": str(data),
            }
            pol = hunt_net.deep_merge(hunt_net.load_policy(), {"packs": {
                "sizes": [3], "min_target_hull": 35, "min_loot_val": 750.0,
                "min_loot_per_ship": 250.0, "allow_healer_patrol": True,
            }})
            # Unarmed Zero Point Triage (power=0, ehp=255) scores quantum_moth as a 3-pack!
            zp_cands = hunt_net.score_pack_targets(
                {"name": "Zero Point", "system": "gsc_0044"}, {"power": 0.0, "ehp": 255.0}, world, pol, {}, {}
            )
            self.assertTrue(len(zp_cands) >= 1)
            self.assertEqual(zp_cands[0]["species"], "quantum_moth")
            self.assertEqual(zp_cands[0]["desired_size"], 3)



    def test_trash_scavenger_wall_cannot_poison_scarce_ore_or_hide_busy_buywall(self):
        now_t = time.time()
        books = [
            # Real multi-station radium_ore bids (45 cr) vs 2-cr 50,000-unit trash wall
            {"base": "confederacy_central_command", "item": "radium_ore", "bid": 45, "bid_qty": 932, "t": now_t},
            {"base": "nova_terra_central", "item": "radium_ore", "bid": 45, "bid_qty": 1093, "t": now_t},
            {"base": "deep_range_outpost", "item": "radium_ore", "bid": 2, "bid_qty": 50000, "t": now_t},
            # Real BUSY silver_ore mega buy-wall at arneb shared with a 200-unit CLTV Bursar order
            {"base": "arneb_base", "item": "silver_ore", "bid": 101, "bid_qty": 468753, "t": now_t},
            {"base": "node_alpha", "item": "silver_ore", "bid": 126, "bid_qty": 87, "t": now_t},
            {"base": "deep_range_outpost", "item": "silver_ore", "bid": 2, "bid_qty": 50000, "t": now_t},
            # Single-station 701 cr silicon_ore pump spoof must STILL be blocked!
            {"base": "node_alpha", "item": "silicon_ore", "bid": 701, "bid_qty": 6, "t": now_t},
            {"base": "grand_exchange", "item": "silicon_ore", "bid": 10, "bid_qty": 8172, "t": now_t},
        ]
        vwm = mg.compute_book_vwm_map(
            books,
            cltv_buy_qty={("arneb_base", "silver_ore"): 200},
            now_t=now_t,
        )
        self.assertGreaterEqual(vwm["radium_ore"]["vwm"], 45.0)
        self.assertGreaterEqual(vwm["silver_ore"]["vwm"], 101.0)
        self.assertLessEqual(vwm["silicon_ore"]["vwm"], 10.5)



    def test_v2_scavenger_bot_wall_stripped_on_ask_confirmed_high_ticket_component(self):
        now_t = time.time()
        # Real power_core book: 35-cr scavenger bots across 5 hubs + 9,736 x 1 real buyer + 2 ask hubs @ 10,655
        books = [
            {"base": "crimson_war_citadel", "item": "power_core", "bid": 9736, "bid_qty": 1, "ask": 0, "ask_qty": 0, "t": now_t},
            {"base": "gold_run", "item": "power_core", "bid": 35, "bid_qty": 220000, "ask": 0, "ask_qty": 0, "t": now_t},
            {"base": "confederacy", "item": "power_core", "bid": 35, "bid_qty": 1800, "ask": 0, "ask_qty": 0, "t": now_t},
            {"base": "grand_exchange", "item": "power_core", "bid": 45, "bid_qty": 740, "ask": 0, "ask_qty": 0, "t": now_t},
            {"base": "rival_a", "item": "power_core", "bid": 0, "bid_qty": 0, "ask": 10655, "ask_qty": 7, "t": now_t},
            {"base": "rival_b", "item": "power_core", "bid": 0, "bid_qty": 0, "ask": 10655, "ask_qty": 24, "t": now_t},
        ]
        vwm = mg.compute_book_vwm_map(books, now_t=now_t)
        self.assertEqual(vwm["power_core"]["vwm"], 9736.0)
        # Real-tier station count must be 1 (NOT inflated to 4 by 35-cr scavenger hubs!)
        self.assertEqual(vwm["power_core"]["stations"], 1)

    def test_v2_single_hub_self_cross_spoof_and_joke_ask_rejected(self):
        now_t = time.time()
        books = [
            # Attack 1: Rival posts BOTH fake bid=50,000x1 AND fake ask=55,000x5 at the SAME station on a 20-cr item
            {"base": "spoof_hub", "item": "widget_a", "bid": 50000, "bid_qty": 1, "ask": 55000, "ask_qty": 5, "t": now_t},
            {"base": "hub_b", "item": "widget_a", "bid": 20, "bid_qty": 500, "ask": 0, "ask_qty": 0, "t": now_t},
            {"base": "hub_c", "item": "widget_a", "bid": 20, "bid_qty": 600, "ask": 0, "ask_qty": 0, "t": now_t},
            # Attack 2: 10,022x1 bid paired with a 13,000,000 cr joke ask at 1 hub (like station_core)
            {"base": "confederacy", "item": "station_core_x", "bid": 10022, "bid_qty": 1, "ask": 0, "ask_qty": 0, "t": now_t},
            {"base": "gold_run", "item": "station_core_x", "bid": 2, "bid_qty": 250, "ask": 0, "ask_qty": 0, "t": now_t},
            {"base": "exp_hub", "item": "station_core_x", "bid": 2, "bid_qty": 500, "ask": 0, "ask_qty": 0, "t": now_t},
            {"base": "joke_hub", "item": "station_core_x", "bid": 0, "bid_qty": 0, "ask": 13000000, "ask_qty": 14, "t": now_t},
        ]
        vwm = mg.compute_book_vwm_map(books, now_t=now_t)
        self.assertLessEqual(vwm["widget_a"]["vwm"], 20.5)
        self.assertLessEqual(vwm["station_core_x"]["vwm"], 2.5)

    def test_v2_symmetric_luld_collar_prevents_instant_2cr_collapse(self):
        with tempfile.TemporaryDirectory() as td:
            t0 = 1_700_000_000.0
            # Seed healthy multi-hub TWAP at 1,000 cr
            res0 = mg.update_price_oracle(td, {
                "thermal_ceramic": {"vwm": 1000.0, "stations": 6, "total_qty": 40, "total_cash": 40000.0}
            }, now_t=t0)
            self.assertEqual(res0["thermal_ceramic"]["fair_price"], 1000.0)
            # 10 minutes later, real bids clear and only 2-cr scavenger bids remain
            res1 = mg.update_price_oracle(td, {
                "thermal_ceramic": {"vwm": 2.0, "stations": 6, "total_qty": 500, "total_cash": 1000.0}
            }, now_t=t0 + 600.0)
            # Symmetric two-sided LULD collar must hold fair_price >= 0.70 * new_twap (never collapse to 2.0!)
            self.assertGreaterEqual(res1["thermal_ceramic"]["fair_price"], 650.0)


    def test_v3_multi_hub_ask_consensus_heals_50cr_scavenger_walls_on_components(self):
        now_t = time.time()
        # Live bug case: processing_core (50 cr scavenger wall, 4 real bids 1844-2529, 4 ask hubs 1400-3088)
        # + hazmat_container (35 cr scavenger wall, 3 q=1 bids 842-851, 4 ask hubs 745-932)
        books = [
            {"base": "h1", "item": "processing_core", "bid": 2529, "bid_qty": 1, "ask": 3088, "ask_qty": 1, "t": now_t},
            {"base": "h2", "item": "processing_core", "bid": 2268, "bid_qty": 1, "ask": 2656, "ask_qty": 5, "t": now_t},
            {"base": "h3", "item": "processing_core", "bid": 1854, "bid_qty": 1, "ask": 1400, "ask_qty": 9, "t": now_t},
            {"base": "h4", "item": "processing_core", "bid": 50, "bid_qty": 458, "ask": 1802, "ask_qty": 32, "t": now_t},
            {"base": "h5", "item": "processing_core", "bid": 50, "bid_qty": 218, "ask": 0, "ask_qty": 0, "t": now_t},
            {"base": "a1", "item": "hazmat_container", "bid": 851, "bid_qty": 1, "ask": 887, "ask_qty": 17, "t": now_t},
            {"base": "a2", "item": "hazmat_container", "bid": 842, "bid_qty": 1, "ask": 882, "ask_qty": 423, "t": now_t},
            {"base": "a3", "item": "hazmat_container", "bid": 842, "bid_qty": 1, "ask": 881, "ask_qty": 11, "t": now_t},
            {"base": "a4", "item": "hazmat_container", "bid": 45, "bid_qty": 906, "ask": 745, "ask_qty": 3, "t": now_t},
        ]
        vwm = mg.compute_book_vwm_map(books, now_t=now_t)
        self.assertGreaterEqual(vwm["processing_core"]["vwm"], 1800.0)
        self.assertGreaterEqual(vwm["hazmat_container"]["vwm"], 800.0)
        # Instant _scav_heal from previously poisoned 50 cr TWAP
        with tempfile.TemporaryDirectory() as td:
            t0 = now_t - 600.0
            mg.update_price_oracle(td, {"processing_core": {"vwm": 50.0, "stations": 2, "total_qty": 500}}, now_t=t0, min_write_interval_s=0)
            healed = mg.update_price_oracle(td, vwm, now_t=now_t, min_write_interval_s=0)
            self.assertGreaterEqual(healed["processing_core"]["fair_price"], 1800.0)
            self.assertGreater(healed["processing_core"]["ask_ref"], 1000.0)
            self.assertGreaterEqual(healed["processing_core"]["ask_stations"], 4)

    def test_v3_avellaneda_stoikov_ask_skew_glosten_milgrom_and_anti_cornering(self):
        deep = {"fair_price": 100.0, "ask_ref": 120.0, "ask_stations": 8, "stations": 6, "total_cash": 120000.0, "liquidity_tier": "DEEP"}
        thin = {"fair_price": 100.0, "ask_ref": 0.0, "ask_stations": 0, "stations": 1, "total_cash": 1200.0, "liquidity_tier": "THIN"}
        self.assertLess(mg.glosten_milgrom_spread_floor(deep), mg.glosten_milgrom_spread_floor(thin))
        self.assertAlmostEqual(mg.glosten_milgrom_spread_floor(deep), 0.16)
        self.assertAlmostEqual(mg.glosten_milgrom_spread_floor(thin), 0.40)

        # Low inventory holds firm premium; heavy inventory skews ask down & hits fair bid
        p_low, hit_low = mg.as_ask_price(local_ask=250, local_bid=90, fair_info=deep, inv_ratio=0.3, floor_p=72)
        p_hi, hit_hi = mg.as_ask_price(local_ask=250, local_bid=90, fair_info=deep, inv_ratio=2.2, floor_p=72)
        self.assertGreater(p_low, p_hi)
        self.assertFalse(hit_low)
        self.assertTrue(hit_hi)
        self.assertLessEqual(p_hi, 115)

        # Anti-'Buyout and Triple' cornering guard
        self.assertTrue(mg.safe_buy_ask_cap("mod_x", 150.0, deep, max_mult=1.80))
        self.assertFalse(mg.safe_buy_ask_cap("mod_x", 900.0, deep, max_mult=1.80))

    def test_v3_silicon_ore_deep_7cr_wall_never_stripped_by_joke_asks_and_small_hi_bids(self):
        now_t = time.time()
        books = [
            {"base": "confed", "item": "silicon_ore", "bid": 7, "bid_qty": 196914, "ask": 468, "ask_qty": 102, "t": now_t},
            {"base": "ge", "item": "silicon_ore", "bid": 10, "bid_qty": 7740, "ask": 362, "ask_qty": 500, "t": now_t},
            {"base": "blood", "item": "silicon_ore", "bid": 670, "bid_qty": 5, "ask": 0, "ask_qty": 0, "t": now_t},
            {"base": "nexus", "item": "silicon_ore", "bid": 453, "bid_qty": 2, "ask": 994, "ask_qty": 1000, "t": now_t},
            {"base": "beid", "item": "silicon_ore", "bid": 200, "bid_qty": 80, "ask": 0, "ask_qty": 0, "t": now_t},
            {"base": "procyon", "item": "silicon_ore", "bid": 0, "bid_qty": 0, "ask": 277, "ask_qty": 56, "t": now_t},
        ]
        vwm = mg.compute_book_vwm_map(books, now_t=now_t)
        self.assertLessEqual(vwm["silicon_ore"]["vwm"], 10.5)

if __name__ == "__main__":
    unittest.main()
