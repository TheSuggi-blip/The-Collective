#!/usr/bin/env python3
"""Every haul policy keeps an own base's stock by the SAME lists as the main policy.

The haulers fly three routes with three policy files (game/haul-policy.json, -trade.json, -builder.json). The lanes
that take stock out of a base (liquidate_surplus, consolidate_to_trader, internal_supply) keep at an own base what
`hub_upkeep_targets` names, and at the central depot what `central_depot_targets` names. Until 2026-12-02 the Trade
file carried its own copy with 7 station goods while the main lane kept, carried in and bought 110: Trade haulers
took the resort's service goods and menu out again (12 trade authenticators bought for the station between 08:18
and 08:54 UTC were withdrawn by a Trade hauler at 09:08, by the station's own activity record; four Trade haulers
had picked that lot), and a service fed that way dies again. A policy is judged as a run loads it (haul.load_policy: the defaults under the file), so a file
that lacks the lists fails too. No game command, no store.

USAGE: python3 -B scripts/tests/test_fleet_haul_policy_family.py
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "game" / "fleet"))

import haul  # noqa: E402

TAKE_OUT = {"liquidate_surplus", "consolidate_to_trader", "internal_supply"}
KEEP_KEYS = ("hub_upkeep_targets", "central_depot_base", "central_depot_targets")


class HaulPolicyFamilyTests(unittest.TestCase):
    def setUp(self):
        self.main = json.loads((ROOT / "game" / "haul-policy.json").read_text(encoding="ascii"))
        self.siblings = sorted((ROOT / "game").glob("haul-policy-*.json"))

    def loaded(self):
        """(file name, the policy as a run of that route loads it) for every sibling that takes stock out of a base."""
        out = []
        for path in self.siblings:
            policy = haul.load_policy(str(path))
            if TAKE_OUT.intersection(policy.get("lanes") or ()):
                out.append((path.name, policy))
        return out

    def test_the_trade_haulers_policy_is_among_the_siblings_that_take_stock_out(self):
        self.assertIn("haul-policy-trade.json", [name for name, _policy in self.loaded()])

    def test_a_policy_that_takes_stock_out_keeps_what_the_main_lane_keeps(self):
        for name, policy in self.loaded():
            for key in KEEP_KEYS:
                self.assertEqual(policy.get(key), self.main.get(key),
                                 "%s: %s differs from game/haul-policy.json (copy it over)" % (name, key))

    def test_the_stations_service_goods_and_venue_menus_are_kept_by_every_such_policy(self):
        goods = set(self.main["hub_upkeep_service_goods"])
        for venue in self.main["hub_upkeep_venue_goods"].values():
            goods.update(venue.get("menu") or {})
        self.assertGreater(len(goods), 20)
        main_station = self.main["hub_upkeep_targets"]["station"]
        kept_by_main = {g for g in goods if int(main_station.get(g) or 0) > 0}
        self.assertTrue({"trade_authenticator", "focused_crystal", "power_cell", "coolant_fluid"} <= kept_by_main)
        for name, policy in self.loaded():
            station = (policy.get("hub_upkeep_targets") or {}).get("station") or {}
            missing = sorted(g for g in kept_by_main if int(station.get(g) or 0) <= 0)
            self.assertEqual(missing, [], "%s lets its haulers carry these out of our station: %s" % (name, missing[:12]))

    def test_the_keep_floor_of_a_sibling_equals_the_main_lanes(self):
        for name, policy in self.loaded():
            for good in ("trade_authenticator", "focused_crystal", "power_cell", "coolant_fluid", "fuel_cell", "steel_plate"):
                self.assertEqual(haul._hub_upkeep_keep_floor(policy, "station", good),
                                 haul._hub_upkeep_keep_floor(self.main, "station", good), "%s: %s" % (name, good))
            for good in ("fuel_cell", "steel_plate", "circuit_board", "hull_patch"):
                self.assertEqual(haul._hub_upkeep_keep_floor(policy, "outpost", good),
                                 haul._hub_upkeep_keep_floor(self.main, "outpost", good), "%s: %s" % (name, good))


if __name__ == "__main__":
    unittest.main()
