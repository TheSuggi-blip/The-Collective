#!/usr/bin/env python3
"""Unit tests for game/fleet/governor.py and game/fleet/scoreboard.py.

Stdlib only. ASCII only.
"""

import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

FLEET = Path(__file__).resolve().parents[2] / "game" / "fleet"
sys.path.insert(0, str(FLEET))
if not FLEET.is_dir():
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import governor  # noqa: E402
import scoreboard  # noqa: E402

NOW = 1764682200  # 2025-12-02T13:30:00Z (deterministic test clock)


def _base_policy(**overrides):
    pol = governor.default_policy()
    pol.update(overrides)
    return pol


def _make_ships(role, route, count, kind="haul", activity="order haul haul-network"):
    return [
        {
            "pilot": "%s-%d" % (role, i),
            "role": role,
            "flies": "%s %s" % (kind, route) if route else None,
            "activity": activity,
            "docked": 0,
            "in_transit": 0,
            "credits": 10000,
        }
        for i in range(1, count + 1)
    ]


class TestDecide(unittest.TestCase):
    def test_shrink_bounded_by_step_pct(self):
        rows = [{"route": "hunt-network", "vph_12h": -93.0, "cph_12h": -93.0, "runs_12h": 120, "max_ships": 140}]
        ships = _make_ships("drone", "hunt-network", 90, kind="hunt_net")
        plans = {"drone": ["hunt-network", "park"]}
        pol = _base_policy(mode="on", step_pct=10, floors={})
        decisions = governor.decide(rows, ships, plans, pol, [], NOW)
        self.assertEqual(len(decisions), 1)
        d = decisions[0]
        self.assertEqual(d["route"], "hunt-network")
        self.assertEqual(d["role"], "drone")
        self.assertEqual(d["from"], 140)
        self.assertEqual(d["to"], 126)
        self.assertLessEqual(d["from"] - d["to"], 140 * 10 // 100)

    def test_vph_fallback_to_cph_and_preference(self):
        # Without vph_12h, falls back to cph_12h.
        rows_cph_only = [{"route": "mine-network", "cph_12h": -200.0, "runs_12h": 40, "max_ships": 50}]
        plans = {"miner": ["mine-network"]}
        pol = _base_policy(mode="on", step_pct=10, floors={})
        dec = governor.decide(rows_cph_only, [], plans, pol, [], NOW)
        self.assertEqual(len(dec), 1)
        self.assertEqual((dec[0]["from"], dec[0]["to"]), (50, 45))

        # When vph_12h is present and positive, overrides negative cph_12h and grows at cap.
        rows_vph = [{"route": "mine-network", "vph_12h": 900.0, "cph_12h": -200.0, "runs_12h": 40, "max_ships": 20}]
        ships = _make_ships("miner", "mine-network", 20, kind="mine_net")
        dec2 = governor.decide(rows_vph, ships, plans, pol, [], NOW)
        self.assertEqual(len(dec2), 1)
        self.assertEqual((dec2[0]["from"], dec2[0]["to"]), (20, 22))

    def test_never_below_floor(self):
        rows = [{"route": "mine-network", "vph_12h": -300.0, "runs_12h": 50, "max_ships": 12}]
        plans = {"miner": ["mine-network"]}
        pol = _base_policy(mode="on", step_pct=25, floors={"mine-network": 10})
        dec = governor.decide(rows, [], plans, pol, [], NOW)
        self.assertEqual(len(dec), 1)
        self.assertEqual(dec[0]["from"], 12)
        self.assertEqual(dec[0]["to"], 10)

        # Already at floor: no change.
        rows[0]["max_ships"] = 10
        self.assertEqual(governor.decide(rows, [], plans, pol, [], NOW), [])

    def test_never_shrink_protected_route(self):
        rows = [{"route": "give-drone-stores-node-beta", "vph_12h": -921.0, "runs_12h": 40, "max_ships": 80}]
        plans = {"drone": ["give-drone-stores-node-beta"]}
        pol = _base_policy(mode="on", step_pct=10, protected=["give-drone-stores-node-beta"])
        self.assertEqual(governor.decide(rows, [], plans, pol, [], NOW), [])

    def test_grow_paying_route_only_at_cap(self):
        rows = [{"route": "haul-network-trade", "vph_12h": 1429.0, "runs_12h": 100, "max_ships": 20}]
        plans = {"hauler": ["haul-network-trade"]}
        pol = _base_policy(mode="on", step_pct=10, grow_if_vph_above=500)

        # Below cap (19 < 20): do not grow.
        ships_below = _make_ships("hauler", "haul-network-trade", 19, kind="haul")
        self.assertEqual(governor.decide(rows, ships_below, plans, pol, [], NOW), [])

        # At cap (20 == 20): grow by step_pct (20 -> 22).
        ships_cap = _make_ships("hauler", "haul-network-trade", 20, kind="haul")
        dec = governor.decide(rows, ships_cap, plans, pol, [], NOW)
        self.assertEqual(len(dec), 1)
        self.assertEqual(dec[0]["route"], "haul-network-trade")
        self.assertEqual(dec[0]["role"], "hauler")
        self.assertEqual((dec[0]["from"], dec[0]["to"]), (20, 22))

        # Below min_runs: do not grow.
        rows_few = [dict(rows[0], runs_12h=10)]
        self.assertEqual(governor.decide(rows_few, ships_cap, plans, pol, [], NOW), [])

    def test_respects_max_moves_per_hour(self):
        rows = [
            {"route": "hunt-network", "vph_12h": -300.0, "runs_12h": 50, "max_ships": 140},
            {"route": "mine-network", "vph_12h": -100.0, "runs_12h": 50, "max_ships": 100},
        ]
        plans = {"drone": ["hunt-network"], "miner": ["mine-network"]}
        pol = _base_policy(mode="on", step_pct=10, max_moves_per_hour=40, floors={})
        hist = [{"time": NOW - 1200, "mode": "on", "route": "other-route", "from": 100, "to": 65, "vph": -50.0}]
        dec = governor.decide(rows, [], plans, pol, hist, NOW)
        self.assertEqual(len(dec), 1)
        self.assertEqual(dec[0]["route"], "hunt-network")
        self.assertEqual((dec[0]["from"], dec[0]["to"]), (140, 135))

        # Budget exhausted: zero moves.
        hist_full = [{"time": NOW - 1200, "mode": "on", "route": "other-route", "from": 100, "to": 60, "vph": -50.0}]
        self.assertEqual(governor.decide(rows, [], plans, pol, hist_full, NOW), [])

        # Moves older than 1 hour do not consume budget.
        hist_old = [{"time": NOW - 3700, "mode": "on", "route": "other-route", "from": 100, "to": 60, "vph": -50.0}]
        dec_old = governor.decide(rows, [], plans, pol, hist_old, NOW)
        self.assertEqual(sum(abs(d["to"] - d["from"]) for d in dec_old), 24)

    def test_respects_cooldown_and_ignores_dry_run_history(self):
        rows = [{"route": "hunt-network", "vph_12h": -120.0, "runs_12h": 50, "max_ships": 100}]
        plans = {"drone": ["hunt-network"]}
        pol = _base_policy(mode="on", step_pct=10, cooldown_min=60, floors={})

        # Applied 30 min ago -> on cooldown.
        hist_recent = [{"time": NOW - 1800, "mode": "on", "route": "hunt-network", "from": 110, "to": 100, "vph": -130.0}]
        self.assertEqual(governor.decide(rows, [], plans, pol, hist_recent, NOW), [])

        # Applied 61 min ago -> cooldown expired.
        hist_past = [{"time": NOW - 3660, "mode": "on", "route": "hunt-network", "from": 110, "to": 100, "vph": -130.0}]
        dec = governor.decide(rows, [], plans, pol, hist_past, NOW)
        self.assertEqual(len(dec), 1)
        self.assertEqual((dec[0]["from"], dec[0]["to"]), (100, 90))

        # Dry-run 5 min ago -> does NOT trigger cooldown.
        hist_dry = [{"time": NOW - 300, "mode": "dry-run", "route": "hunt-network", "from": 100, "to": 90, "vph": -120.0}]
        dec_dry = governor.decide(rows, [], plans, pol, hist_dry, NOW)
        self.assertEqual(len(dec_dry), 1)

    def test_breaker_trips_without_improvement(self):
        rows = [{"route": "hunt-network", "vph_12h": -120.0, "runs_12h": 60, "max_ships": 80}]
        plans = {"drone": ["hunt-network"]}
        pol = _base_policy(mode="on", step_pct=10, cooldown_min=60, breaker={"changes": 3, "hours": 6}, floors={})
        hist = [
            {"time": NOW - 5 * 3600, "mode": "on", "route": "hunt-network", "from": 110, "to": 100, "vph": -100.0},
            {"time": NOW - 3.5 * 3600, "mode": "on", "route": "hunt-network", "from": 100, "to": 90, "vph": -110.0},
            {"time": NOW - 2 * 3600, "mode": "on", "route": "hunt-network", "from": 90, "to": 80, "vph": -115.0},
        ]
        dec = governor.decide(rows, [], plans, pol, hist, NOW)
        self.assertEqual(len(dec), 1)
        self.assertTrue(dec[0].get("flagged"))
        self.assertEqual(dec[0]["from"], 80)
        self.assertEqual(dec[0]["to"], 80)
        self.assertIn("breaker", dec[0]["reason"])

        # If vph improved above the first change (-50 > -100), breaker does NOT trip.
        rows_better = [{"route": "hunt-network", "vph_12h": -50.0, "runs_12h": 60, "max_ships": 80}]
        dec_ok = governor.decide(rows_better, [], plans, pol, hist, NOW)
        self.assertEqual(len(dec_ok), 1)
        self.assertFalse(dec_ok[0].get("flagged", False))
        self.assertEqual((dec_ok[0]["from"], dec_ok[0]["to"]), (80, 72))


def _build_fixture(tmp_path, mode="dry-run", treasury=500000, include_vph=True):
    game_dir = tmp_path / "game"
    data_dir = tmp_path / "data"
    (game_dir / "routes" / "plans").mkdir(parents=True, exist_ok=True)
    (data_dir / "store").mkdir(parents=True, exist_ok=True)
    (data_dir / "fleet").mkdir(parents=True, exist_ok=True)

    pol = governor.default_policy()
    pol["mode"] = mode
    pol["floors"] = {}
    (game_dir / "governor-policy.json").write_text(json.dumps(pol, indent=1) + "\n", encoding="ascii")
    (game_dir / "upgrade-policy.json").write_text(
        json.dumps({"t1_treasury_floor_cr": 300000, "treasury_floor_cr": 1200000, "other_setting": "keep"}, indent=1) + "\n",
        encoding="ascii",
    )
    (game_dir / "mine-policy.json").write_text(
        json.dumps({"pirate_avoid_hours": 4, "relocate_max_jumps": 10}, indent=1) + "\n", encoding="ascii"
    )
    (game_dir / "hunt-policy.json").write_text(
        json.dumps({"pirate_avoid_hours": 4, "relocate_max_jumps": 10}, indent=1) + "\n", encoding="ascii"
    )
    (game_dir / "haul-policy.json").write_text(
        json.dumps({"own_hub_stronghold_quiet_hours": 3}, indent=1) + "\n", encoding="ascii"
    )

    route_doc = {"id": "hunt-network", "kind": "hunt_net", "max_ships": 100}
    (game_dir / "routes" / "hunt-network.json").write_text(json.dumps(route_doc, indent=1) + "\n", encoding="ascii")
    plan_doc = {"role": "drone", "routes": ["hunt-network", "park"]}
    (game_dir / "routes" / "plans" / "drone.json").write_text(json.dumps(plan_doc, indent=1) + "\n", encoding="ascii")

    db_path = data_dir / "store" / "read.db"
    conn = sqlite3.connect(str(db_path))
    try:
        if include_vph:
            conn.execute(
                "CREATE TABLE route_earnings (route TEXT, kind TEXT, grp TEXT, hours_since INTEGER, "
                "runs_4h INTEGER, cph_4h REAL, vph_4h REAL, runs_12h INTEGER, cph_12h REAL, vph_12h REAL, "
                "runs_24h INTEGER, cph_24h REAL, vph_24h REAL)"
            )
            conn.execute(
                "INSERT INTO route_earnings VALUES ('hunt-network','hunt_net','service',0, 20,-150.0,-150.0, 60,-150.0,-150.0, 120,-140.0,-140.0)"
            )
            conn.execute(
                "INSERT INTO route_earnings VALUES ('haul-network-trade','haul','paying',0, 30,1400.0,1400.0, 100,1429.0,1429.0, 200,1300.0,1300.0)"
            )
        else:
            conn.execute(
                "CREATE TABLE route_earnings (route TEXT, kind TEXT, grp TEXT, hours_since INTEGER, "
                "runs_4h INTEGER, cph_4h REAL, runs_12h INTEGER, cph_12h REAL, runs_24h INTEGER, cph_24h REAL)"
            )
            conn.execute(
                "INSERT INTO route_earnings VALUES ('hunt-network','hunt_net','service',0, 20,-150.0, 60,-150.0, 120,-140.0)"
            )
            conn.execute(
                "INSERT INTO route_earnings VALUES ('haul-network-trade','haul','paying',0, 30,1400.0, 100,1429.0, 200,1300.0)"
            )
        conn.execute("CREATE TABLE routes (id TEXT, kind TEXT, grp TEXT, status TEXT, max_ships INTEGER, once INTEGER)")
        conn.execute("INSERT INTO routes VALUES ('hunt-network','hunt_net','service',NULL,100,0)")
        conn.execute("INSERT INTO routes VALUES ('haul-network-trade','haul','paying',NULL,20,0)")
        conn.execute(
            "CREATE TABLE ships (pilot TEXT, role TEXT, status TEXT, activity TEXT, docked INTEGER, in_transit INTEGER, credits INTEGER, flies TEXT)"
        )
        conn.execute("INSERT INTO ships VALUES ('drone-1','drone','connected','order hunt_net hunt-network',0,0,15000,'hunt_net hunt-network')")
        conn.execute("INSERT INTO ships VALUES ('drone-2','drone','connected','idle',1,0,12000,'hunt_net hunt-network')")
        conn.execute("INSERT INTO ships VALUES ('hauler-1','hauler','connected','goal prepare-at-station',0,1,25000,'haul haul-network-trade')")
        conn.execute("CREATE TABLE plan_routes (role TEXT, n INTEGER, route TEXT, ships INTEGER)")
        conn.execute("INSERT INTO plan_routes VALUES ('drone',1,'hunt-network',2)")
        conn.execute("INSERT INTO plan_routes VALUES ('hauler',1,'haul-network-trade',1)")
        conn.execute("CREATE TABLE faction (treasury INTEGER)")
        conn.execute("INSERT INTO faction VALUES (?)", (treasury,))
        conn.execute(
            "CREATE TABLE stats_money_hour (hour INTEGER, division TEXT, minutes REAL, income REAL, costs REAL, fuel REAL, net REAL, wallets_end REAL, treasury REAL)"
        )
        base_hr = (NOW // 3600) * 3600
        for h_off in range(1, 7):
            conn.execute(
                "INSERT INTO stats_money_hour VALUES (?,?,?,?,?,?,?,?,?)",
                (base_hr - h_off * 3600, "Fleet", 60.0, 100000.0, 80000.0, 30000.0, 20000.0, 52000.0, float(treasury)),
            )
        conn.execute("CREATE TABLE runs (pilot TEXT, route TEXT, t INTEGER)")
        # Give haul-network-trade a recent run, leave hunt-network with 0 runs in 2h.
        conn.execute("INSERT INTO runs VALUES ('hauler-1','haul-network-trade',?)", (NOW - 600,))
        conn.commit()
    finally:
        conn.close()
    return game_dir, data_dir


class TestRunAndKillSwitch(unittest.TestCase):
    def test_dry_run_writes_log_and_changes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            game_dir, data_dir = _build_fixture(Path(td), mode="dry-run")
            calls = []

            def spy(*args):
                calls.append(args)
                return True, "should not be called"

            code, lines, decisions = governor.run_pass(
                game_dir, data_dir, apply_changes=True, log_decisions=True, now=NOW, raise_cap_fn=spy
            )
            self.assertEqual(code, 0)
            self.assertEqual(calls, [])
            self.assertEqual(len(decisions), 1)
            self.assertTrue(any("DRY-RUN" in ln for ln in lines))

            # Route file unchanged.
            route_after = json.loads((game_dir / "routes" / "hunt-network.json").read_text(encoding="ascii"))
            self.assertEqual(route_after["max_ships"], 100)

            # Log written with all required keys.
            log_path = data_dir / "fleet" / "governor.jsonl"
            self.assertTrue(log_path.is_file())
            entries = [json.loads(ln) for ln in log_path.read_text(encoding="ascii").splitlines() if ln.strip()]
            self.assertEqual(len(entries), 1)
            for key in ("time", "mode", "route", "role", "from", "to", "vph", "runs", "reason"):
                self.assertIn(key, entries[0])
            self.assertEqual(entries[0]["mode"], "dry-run")
            self.assertEqual((entries[0]["from"], entries[0]["to"]), (100, 90))

    def test_kill_switch_stops_run(self):
        with tempfile.TemporaryDirectory() as td:
            game_dir, data_dir = _build_fixture(Path(td), mode="on")
            (data_dir / "fleet" / "governor.off").write_text("paused\n", encoding="ascii")
            calls = []

            def spy(*args):
                calls.append(args)
                return True, "should not be called"

            code, lines, decisions = governor.run_pass(
                game_dir, data_dir, apply_changes=True, log_decisions=True, now=NOW, raise_cap_fn=spy
            )
            self.assertEqual(code, 0)
            self.assertEqual(calls, [])
            self.assertEqual(decisions, [])
            self.assertTrue(any("OFF" in ln or "kill switch" in ln for ln in lines))
            self.assertFalse((data_dir / "fleet" / "governor.jsonl").exists())

    def test_on_mode_invokes_raise_cap_and_logs(self):
        with tempfile.TemporaryDirectory() as td:
            game_dir, data_dir = _build_fixture(Path(td), mode="on")
            calls = []

            def spy(gdir, ddir, who, rid, ships, stamp):
                calls.append((rid, ships, who))
                return True, "committed deadbeef as %s: %s -> %d" % (who, rid, ships)

            code, lines, decisions = governor.run_pass(
                game_dir, data_dir, apply_changes=True, log_decisions=True, now=NOW, who="Trinity", raise_cap_fn=spy
            )
            self.assertEqual(code, 0)
            self.assertEqual(calls, [("hunt-network", 90, "Trinity")])
            self.assertEqual(len(decisions), 1)
            self.assertTrue(any("APPLIED" in ln for ln in lines))


class TestKnobs(unittest.TestCase):
    def test_knob_set_refuses_unknown_name(self):
        with tempfile.TemporaryDirectory() as td:
            game_dir, _data_dir = _build_fixture(Path(td))
            with self.assertRaises(ValueError):
                governor.knob_set(game_dir, "not.a.knob", 10)
            with self.assertRaises(ValueError):
                governor.knob_set(game_dir, "governor.protected", "[]")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = governor.main(["knob", "set", "not.a.knob", "10", "--root", str(game_dir)])
            self.assertEqual(rc, 1)
            self.assertIn("REFUSED", buf.getvalue())

    def test_knob_set_refuses_out_of_bounds(self):
        with tempfile.TemporaryDirectory() as td:
            game_dir, _data_dir = _build_fixture(Path(td))
            bad_cases = [
                ("governor.mode", "auto"),
                ("governor.step_pct", 0),
                ("governor.step_pct", 26),
                ("governor.step_pct", True),
                ("governor.step_pct", "abc"),
                ("governor.max_moves_per_hour", -1),
                ("governor.max_moves_per_hour", 101),
                ("governor.grow_if_vph_above", -1),
                ("governor.grow_if_vph_above", 5001),
                ("governor.shrink_if_vph_below", -2001),
                ("governor.shrink_if_vph_below", 1001),
                ("upgrades.t1_floor", 99999),
                ("upgrades.t2_floor", 20000001),
                ("pirates.mine_hours", 0),
                ("pirates.hunt_hours", 13),
                ("pirates.haul_quiet_hours", 0),
                ("mining.relocate_max_jumps", 1),
                ("hunting.relocate_max_jumps", 31),
            ]
            for name, bad_val in bad_cases:
                with self.subTest(name=name, val=bad_val):
                    with self.assertRaises(ValueError):
                        governor.knob_set(game_dir, name, bad_val)

    def test_knob_set_preserves_other_keys_and_uses_trinity(self):
        with tempfile.TemporaryDirectory() as td:
            game_dir, _data_dir = _build_fixture(Path(td))
            commits = []

            def fake_commit(path, repo_dir, message, who):
                commits.append((Path(path).name, message, who))
                return True, "committed abc1234 as %s" % who

            ok, msg, old_v, new_v = governor.knob_set(
                game_dir, "upgrades.t1_floor", "500000", commit_fn=fake_commit
            )
            self.assertTrue(ok)
            self.assertEqual((old_v, new_v), (300000, 500000))
            self.assertEqual(commits[0][0], "upgrade-policy.json")
            self.assertEqual(commits[0][2], "Trinity")
            self.assertIn("500000", msg)

            saved = json.loads((game_dir / "upgrade-policy.json").read_text(encoding="ascii"))
            self.assertEqual(saved["t1_treasury_floor_cr"], 500000)
            self.assertEqual(saved["treasury_floor_cr"], 1200000)
            self.assertEqual(saved["other_setting"], "keep")

            # Negative numeric value parses cleanly too.
            ok2, _msg2, _o2, new2 = governor.knob_set(
                game_dir, "governor.shrink_if_vph_below", "-500", commit_fn=fake_commit
            )
            self.assertTrue(ok2)
            self.assertEqual(new2, -500)

    def test_knob_list_mentions_fill_lift(self):
        with tempfile.TemporaryDirectory() as td:
            game_dir, _data_dir = _build_fixture(Path(td))
            text = "\n".join(governor.format_knob_list(game_dir))
            for name in governor.KNOBS:
                self.assertIn(name, text)
            self.assertIn("fill", text)
            self.assertIn("lift", text)


class TestScoreboard(unittest.TestCase):
    def test_scoreboard_layout_and_red_flags(self):
        with tempfile.TemporaryDirectory() as td:
            game_dir, data_dir = _build_fixture(Path(td), mode="dry-run", treasury=80000, include_vph=False)
            pool_dir = data_dir / "fleet" / "host" / "pools" / "haulers"
            pool_dir.mkdir(parents=True, exist_ok=True)
            (pool_dir / "state.json").write_text(
                json.dumps({"pool": "haulers", "cache": {"order_books": [2, 420.0, 12], "fast": [10, 5.0, 0]}}),
                encoding="ascii",
            )
            governor.append_history(data_dir, [{
                "time": governor._iso_utc(NOW - 120),
                "mode": "dry-run",
                "route": "hunt-network",
                "role": "drone",
                "from": 100,
                "to": 90,
                "vph": -150.0,
                "runs": 60,
                "reason": "shrink: cph -150.0 < 0",
            }])

            text = scoreboard.build_scoreboard(game_dir, data_dir, now=NOW)
            lines = text.splitlines()
            self.assertLessEqual(len(lines), 50)
            for heading in ("SCOREBOARD", "MONEY", "ROLES", "ROUTES", "GOVERNOR", "KNOBS", "RED FLAGS"):
                self.assertIn(heading, text)
            self.assertIn("cph_12h", text)
            self.assertIn("LOW TREASURY", text)
            self.assertIn("SLOW POOL", text)
            self.assertIn("IDLE ROLE drone", text)
            self.assertIn("STALLED ROUTE hunt-network", text)

            # Role-filtered scoreboard works and stays compact.
            scoped = scoreboard.build_scoreboard(game_dir, data_dir, role="hauler", now=NOW)
            self.assertIn("role=hauler", scoped)
            self.assertLessEqual(len(scoped.splitlines()), 50)


if __name__ == "__main__":
    unittest.main()
