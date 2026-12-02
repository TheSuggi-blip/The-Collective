#!/usr/bin/env python3
"""A run told to stop while it waits for an engine goal leaves within STOP_WITHIN seconds (census, hunt, hunt_net, mine,
mine_net); a stopped hunt gives the engine back its own answer to a fight; a stopped mining run leaves without its drain;
a mining run's end reads only the tail of the run record; passenger_net's board poll ends at its bound.

The engine answers a goal when the goal has ended, minutes later. runhost.py tells a hosted run to stop at its next
sleep (runhost.world: time.sleep is the run's own); a run that waited in one read for the answer heard nothing, and
on 2026-12-02 about 60 runs a handover were still on the retiring worker when it was killed 450 s later. Each test here
starts a made-up engine on the loopback (127.0.0.1, a free port) that holds every goal unanswered, starts the wait in a
thread with the run host's own world (a Stop event and the time.sleep it reads), tells the stop once the engine holds
the goal, and measures the seconds until the wait has ended.
STOP_WITHIN = 8 s: LISTEN_SLICE (5 s, the poll of the listening connection) and 3 s for the threads. Offline: no
engine, no live store; a guard refuses every connection that is not to the loopback.

USAGE: python3 -B scripts/tests/test_fleet_stop_in_goal.py
"""
import ast
import contextlib
import http.client
import http.server
import importlib.util
import io
import json
import os
import pathlib
import select
import shutil
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FLEET = ROOT / "game" / "fleet"
sys.path.insert(0, str(FLEET))
STOP_WITHIN = 8.0
MEASURED = []                                  # (test, seconds from the stop to the end of the wait), printed at the end

_REAL_CONNECT = socket.create_connection


def _loopback_only(address, *args, **kwargs):
    if str(address[0]) not in ("127.0.0.1", "localhost"):
        raise OSError("test guard: no connection beyond the loopback (%s)" % (address,))
    return _REAL_CONNECT(address, *args, **kwargs)


socket.create_connection = _loopback_only          # never the live gate, whatever a module's GATE says


def load(name, alias):
    spec = importlib.util.spec_from_file_location(alias, FLEET / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RUNHOST = load("runhost", "runhost_stop_in_goal")


class Engine:
    """A made-up engine on the loopback: every goal is held unanswered until `release`; the rest answers at once."""

    def __init__(self, cargo=None):
        self.goals, self.calls = [], []
        self.goal_in = threading.Event()
        self.release = threading.Event()
        self.cargo = cargo if cargo is not None else [{"item_id": "iron_ore", "quantity": 10}]
        engine = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args):
                pass

            def answer(self, code, value):
                data = json.dumps(value).encode("utf-8")
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass                                   # the client left: as the engine sees a run that left

            def body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}

            def route(self):
                body = self.body()
                engine.calls.append((self.command, self.path, body))
                if self.command == "POST" and self.path.endswith("/goal"):
                    engine.goals.append(body)
                    engine.goal_in.set()
                    engine.release.wait(120)
                    return self.answer(200, {"success": True})
                if self.path.endswith("/state/cargo"):
                    return self.answer(200, engine.cargo)
                if self.path.endswith("/loop"):
                    return self.answer(200, {"running": True} if self.command == "GET" else {})
                if self.path.endswith("/raw") or self.path.endswith("/combat-mode"):
                    return self.answer(200, {"structuredContent": {}})
                return self.answer(200, {"hasExecutingGoal": False, "hasRunningJob": False,
                                         "state": {"credits": 100, "ship": {"fuel": 50, "max_fuel": 100}}})

            do_GET = do_POST = do_DELETE = do_PATCH = route

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


def take(path, names, space):
    """Run, in `space` and in file order, the top-level functions, classes and assignments of `path` named in `names`
    (the runner flies when it is loaded, so its parts are taken out of its syntax tree); the names found."""
    tree = ast.parse(Path(path).read_text(encoding="ascii"))
    keep, found = [], set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names:
            keep.append(node)
            found.add(node.name)
        elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in node.targets):
            keep.append(node)
            found.update(t.id for t in node.targets if isinstance(t, ast.Name))
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(path), "exec"), space)
    return found


LISTENING = ("LISTEN_SLICE", "listen", "ListeningConnection", "ListeningHandler", "LISTENER")


class StopCase(unittest.TestCase):
    """One made-up engine and one run host world (its Stop and the time module the run sees) per test."""

    def setUp(self):
        self.engine = Engine()
        self.addCleanup(self.engine.close)
        self.stop = RUNHOST.Stop()
        _scope, mods, _leaving = RUNHOST.world(FLEET / "census.py", {"pilot": "test-pilot", "argv": [], "env": {}}, io.StringIO(), self.stop)
        self.time = mods["time"]                         # the run's own time: its sleep hears the stop
        self.said = []

    def tell(self):
        self.stop.why = RUNHOST.LEAVING
        self.stop.set()

    def told_while_waiting(self, target, before=1.0):
        """Start `target` in a thread, tell the stop once the engine holds its goal: (still waiting, outcome, seconds
        from the stop to the end of the wait)."""
        outcome = {}

        def body():
            try:
                outcome["value"] = target()
            except BaseException as error:                # the stop ends a run with SystemExit
                outcome["error"] = error
            outcome["ended"] = time.monotonic()

        thread = threading.Thread(target=body, daemon=True)
        thread.start()
        self.assertTrue(self.engine.goal_in.wait(15), "the goal never reached the made-up engine")
        time.sleep(before)
        told = time.monotonic()
        self.tell()
        thread.join(STOP_WITHIN)
        waiting = thread.is_alive()
        seconds = outcome.get("ended", time.monotonic()) - told
        MEASURED.append((self.id().rsplit(".", 1)[-1], "still waiting after %.1f s" % seconds if waiting else "left after %.1f s" % seconds))
        return waiting, outcome, seconds

    def assert_left(self, waiting, outcome, seconds):
        self.assertFalse(waiting, "still waiting for the goal %.0f s after the stop" % seconds)
        self.assertLessEqual(seconds, STOP_WITHIN)


class CensusGoalTests(StopCase):
    def space(self):
        space = {"__name__": "census_parts", "json": json, "os": os, "time": self.time, "urllib": urllib, "http": http,
                 "select": select, "GATE": self.engine.url, "P": "test-scout", "pilot": "test-scout",
                 "OPENER": urllib.request.build_opener(urllib.request.ProxyHandler({})), "say": self.said.append}
        found = take(FLEET / "census.py", ("call", "goal", "raw", "free_from_battle", "LAST_GOAL_ERR") + LISTENING, space)
        self.assertTrue({"call", "goal"} <= found)
        return space

    def test_a_scout_told_to_stop_inside_its_goal_leaves_within_seconds(self):
        space = self.space()
        waiting, outcome, seconds = self.told_while_waiting(lambda: space["goal"]("navigate-to-system", {"targetSystemId": "sys_far"}))
        self.assert_left(waiting, outcome, seconds)
        self.assertIsInstance(outcome.get("error"), SystemExit)
        self.assertEqual(outcome["error"].code, RUNHOST.LEAVING)

    def test_a_scout_told_to_stop_between_two_goals_sends_no_new_goal(self):
        space = self.space()
        self.tell()                                      # told while it read a place: the next goal is not started
        outcome = {}

        def body():
            try:
                outcome["value"] = space["goal"]("go-to-poi", {"targetPoiId": "poi_next"})
            except BaseException as error:
                outcome["error"] = error

        thread = threading.Thread(target=body, daemon=True)
        thread.start()
        thread.join(STOP_WITHIN)
        self.assertFalse(thread.is_alive(), "still waiting for a goal it was told not to start")
        self.assertIsInstance(outcome.get("error"), SystemExit)
        self.assertEqual(self.engine.goals, [], "a goal was sent after the stop")


class HuntGoalTests(StopCase):
    def test_a_hunter_told_to_stop_inside_its_travel_goal_leaves_within_seconds(self):
        space = {"__name__": "hunt_parts", "json": json, "os": os, "time": self.time, "urllib": urllib, "http": http,
                 "select": select, "GATE": self.engine.url, "P": "test-hunter", "pilot": "test-hunter",
                 "OPENER": urllib.request.build_opener(urllib.request.ProxyHandler({})), "say": self.said.append}
        self.assertTrue({"call", "goal"} <= take(FLEET / "hunt.py", ("call", "goal") + LISTENING, space))
        waiting, outcome, seconds = self.told_while_waiting(lambda: space["goal"]("navigate-to-system", {"targetSystemId": "sys_herd"}))
        self.assert_left(waiting, outcome, seconds)
        self.assertIsInstance(outcome.get("error"), SystemExit)


class HuntFleeTests(unittest.TestCase):
    """The kill leaves a hunter in the combat mode `external` (the engine waits for a driver that is gone); a stopped
    run sets it back to `flee` on its way out."""

    def parts(self):
        sent = []

        def call(method, path, body=None, timeout=900):
            sent.append((method, path, dict(body or {})))
            return 200, {"mode": (body or {}).get("mode")}

        space = {"json": json, "call": call, "say": lambda text: None, "P": "test-hunter"}
        found = take(FLEET / "hunt.py", ("combat_mode", "flee_on_leave", "COMBAT"), space)
        self.assertIn("flee_on_leave", found, "hunt.py sets nothing back when a run ends in the combat mode external")
        return space, sent

    def test_a_run_that_ends_in_external_sets_flee_and_one_that_set_flee_sends_nothing(self):
        space, sent = self.parts()
        space["combat_mode"]("external")
        space["flee_on_leave"]()
        self.assertEqual([b.get("mode") for _m, p, b in sent if p.endswith("/combat-mode")], ["external", "flee"])
        del sent[:]
        space["flee_on_leave"]()                          # flee already set: nothing more
        self.assertEqual(sent, [])

    def test_the_exit_hook_is_registered_after_the_mode_and_after_the_order(self):
        tree = ast.parse((FLEET / "hunt.py").read_text(encoding="ascii"))
        src = ast.unparse
        lines = {src(n): n.lineno for n in tree.body}
        hook = [n.lineno for n in tree.body if "atexit.register(flee_on_leave)" in src(n)]
        mode = [n.lineno for n in tree.body if "combat_mode('external')" in src(n)]
        order = [n.lineno for n in tree.body if "atexit.register(order_done)" in src(n)]
        self.assertTrue(hook and mode and order and lines, "hunt.py registers no flee hook")
        self.assertGreater(hook[0], mode[0])              # only a run that set `external` registers it
        self.assertGreater(hook[0], order[0])             # the last registered runs first: the mode before the order


class HuntNetGoalTests(StopCase):
    def setUp(self):
        super().setUp()
        import hunt_net
        self.hunt_net = hunt_net
        saved = (hunt_net.GATE, hunt_net.time)
        self.addCleanup(lambda: (setattr(hunt_net, "GATE", saved[0]), setattr(hunt_net, "time", saved[1])))
        hunt_net.GATE, hunt_net.time = self.engine.url, self.time     # as the run's own script sees them

    def test_a_relocating_hunter_told_to_stop_inside_its_goal_leaves_within_seconds(self):
        waiting, outcome, seconds = self.told_while_waiting(lambda: self.hunt_net._goal_msg(
            "test-hunter", "prepare-at-station", {"systemId": "sys_hub", "poiId": "poi_hub", "baseId": "base_hub", "refuel": True}, timeout_s=540))
        self.assert_left(waiting, outcome, seconds)
        self.assertIsInstance(outcome.get("error"), SystemExit)


class MineSaleTests(StopCase):
    """mine.py ends a run by docking at its station with the last load (a goal of many jumps at times)."""

    def setUp(self):
        super().setUp()
        self.data = tempfile.mkdtemp(prefix="stop-in-goal-mine-")
        self.addCleanup(shutil.rmtree, self.data, True)
        self.mine = load("mine", "mine_stop_in_goal")
        self.mine.GATE, self.mine.DATA, self.mine.time = self.engine.url, self.data, self.time
        fake = types.ModuleType("division")
        fake.require = lambda pilot, data=None: None
        saved = sys.modules.get("division")
        sys.modules["division"] = fake
        self.addCleanup(lambda: sys.modules.__setitem__("division", saved) if saved else sys.modules.pop("division", None))

    def test_a_miner_told_to_stop_on_its_way_to_the_station_leaves_and_writes_its_row(self):
        argv = ["mine.py", "test-miner", "sys_a:belt_a", "sys_a:poi_a:base_a", "--minutes", "0", "--route", "mine-test"]
        saved = sys.argv
        self.addCleanup(lambda: setattr(sys, "argv", saved))
        sys.argv = argv
        with contextlib.redirect_stdout(io.StringIO()):
            waiting, outcome, seconds = self.told_while_waiting(self.mine.main)
        self.assert_left(waiting, outcome, seconds)
        self.assertEqual(outcome.get("value"), 0, "the run did not end as a run ends: %r" % (outcome.get("error"),))
        rows = [json.loads(line) for line in Path(self.data, "routes", "runs.jsonl").read_text().splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertIn(RUNHOST.LEAVING, rows[0]["notes"])


class MineNetTests(StopCase):
    def setUp(self):
        super().setUp()
        import mine_net
        self.mine_net = mine_net
        saved = {k: getattr(mine_net, k) for k in ("GATE", "time", "DATA") if hasattr(mine_net, k)}
        self.addCleanup(lambda: [setattr(mine_net, k, v) for k, v in saved.items()])
        self.addCleanup(lambda: "GATE" in saved or not hasattr(mine_net, "GATE") or delattr(mine_net, "GATE"))
        mine_net.GATE, mine_net.time = self.engine.url, self.time

    def test_a_relocating_miner_told_to_stop_inside_its_goal_leaves_within_seconds(self):
        relocate = getattr(self.mine_net, "relocate", None)
        self.assertIsNotNone(relocate, "mine_net relocates through gate.call: one read of up to 420 s, no stop heard")
        waiting, outcome, seconds = self.told_while_waiting(lambda: relocate("test-miner", {"system": "sys_hub", "poi": "poi_hub", "base": "base_hub"}))
        self.assert_left(waiting, outcome, seconds)
        self.assertIsInstance(outcome.get("error"), SystemExit)


class Quick:
    """The time module with an instant sleep (the drain's 11 s pauses)."""

    def __getattr__(self, name):
        return (lambda seconds: None) if name == "sleep" else getattr(time, name)


class MineNetEndTests(unittest.TestCase):
    """mine_net.main around one mining run, every planner replaced: what it does after the run."""

    def setUp(self):
        import mine_net
        self.mine_net = mine_net
        self.data = Path(tempfile.mkdtemp(prefix="stop-in-goal-mine-net-"))
        self.addCleanup(shutil.rmtree, str(self.data), True)
        (self.data / "routes").mkdir(parents=True)
        (self.data / "fleet" / "ships").mkdir(parents=True)
        self.after_run, self.gate_calls, self.marked = [], [], []
        names = ("DATA", "time", "signal", "load_policy", "load_graph_and_world", "load_claims_state", "count_static_mine_orders",
                 "score_belt_candidates", "claim_belt_atomic", "release_belt_claim", "_mark_unreachable_belt")
        saved = {k: getattr(mine_net, k) for k in names}
        self.addCleanup(lambda: [setattr(mine_net, k, v) for k, v in saved.items()])
        mine_net.DATA, mine_net.time = self.data, Quick()
        mine_net.signal = types.SimpleNamespace(signal=lambda *a: None, SIGTERM=15, SIGINT=2)
        mine_net.load_policy = lambda path=None: {"enabled": True, "auto_drain_personal_to_lockbox": True, "cooldown_minutes": 90}
        mine_net.load_graph_and_world = lambda *a, **k: {"lockbox_bases": {"base_a"}, "owned_outpost_bases": set(), "bursar_bases": set()}
        mine_net.load_claims_state = lambda *a, **k: ({}, {})
        mine_net.count_static_mine_orders = lambda *a, **k: {}
        mine_net.score_belt_candidates = lambda *a, **k: [{"belt_key": "sys_a:belt_a", "cap": 3, "resource": "iron_ore", "tier": "craft",
                                                          "hops": 1, "st_hops": 1, "station": "sys_a:poi_a:base_a", "score": 1.0}]
        mine_net.claim_belt_atomic = lambda *a, **k: True
        mine_net.release_belt_claim = lambda *a, **k: 1
        mine_net._mark_unreachable_belt = lambda data, pilot, belt, ttl_s=0, now_t=None: self.marked.append((pilot, belt))
        test = self

        def gate_call(method, path, body=None, timeout=30):
            test.gate_calls.append((bool(test.after_run), (body or {}).get("action")))
            docked = "base_a" if test.after_run else ""
            return 200, json.dumps({"structuredContent": {"player": {"docked_at_base": docked}, "ship": {"cargo_capacity": 100, "cargo_used": 0},
                                                          "items": [{"item_id": "iron_ore", "quantity": 20}]}})
        self.modules = {"division": types.SimpleNamespace(require=lambda pilot, data=None: None),
                        "gate": types.SimpleNamespace(call=gate_call)}
        for name, module in self.modules.items():
            saved_m = sys.modules.get(name)
            sys.modules[name] = module
            self.addCleanup(lambda n=name, s=saved_m: sys.modules.__setitem__(n, s) if s else sys.modules.pop(n, None))

    def run_main(self, line):
        test = self

        def run_in_thread(script, argv, pilot, what, env_extra=None, on_line=None, caller_stdout=None, caller_sleep=None):
            if on_line and line:
                on_line(line)
            test.after_run.append(True)
            return 0
        saved = sys.modules.get("runhost")
        sys.modules["runhost"] = types.SimpleNamespace(run_in_thread=run_in_thread)
        self.addCleanup(lambda: sys.modules.__setitem__("runhost", saved) if saved else sys.modules.pop("runhost", None))
        with contextlib.redirect_stdout(io.StringIO()):
            return self.mine_net.main(["test-miner", "--minutes", "1"])

    def test_a_run_whose_mining_heard_the_stop_leaves_without_the_drain_and_one_not_stopped_drains(self):
        (self.data / "routes" / "runs.jsonl").write_text("", encoding="ascii")
        self.run_main("")                                 # not stopped: the drain runs as before
        self.assertIn("withdraw", [a for after, a in self.gate_calls if after])
        del self.gate_calls[:], self.after_run[:]
        self.run_main("10:00:00 test-miner told to stop (%s): the loop is ended and the row written; nothing is sold or stored" % RUNHOST.LEAVING)
        self.assertEqual([c for c in self.gate_calls if c[0]], [], "the drain sent commands after the stop")

    def test_the_end_of_a_run_reads_the_tail_of_the_run_record_not_all_of_it(self):
        filler = json.dumps({"route": "census-network", "kind": "census", "pilot": "someone else", "notes": ["x" * 200]}) + "\n"
        last = json.dumps({"route": "mine-network", "kind": "mine", "pilot": "test-miner", "ore": 0, "minutes": 1.0,
                           "notes": ["the loop ended by itself: Target system not found"]}) + "\n"
        (self.data / "routes" / "runs.jsonl").write_text(filler * 12000 + last, encoding="ascii")      # about 3 MB
        whole = []
        real = pathlib.Path.read_text

        def read_text(path, *a, **k):
            if path.name == "runs.jsonl":
                whole.append(str(path))
            return real(path, *a, **k)
        pathlib.Path.read_text = read_text
        self.addCleanup(lambda: setattr(pathlib.Path, "read_text", real))
        self.modules["gate"].call = lambda *a, **k: (200, "{}")        # no drain here: the end only
        self.run_main("")
        self.assertEqual(whole, [], "the whole run record was read at the run's end")
        self.assertEqual(self.marked, [("test-miner", "sys_a:belt_a")])


class PassengerBoardsTests(unittest.TestCase):
    """passenger_net polls the station boards two at a time under the board lock for at most 35 s; the run hears a
    stop at its next sleep, after the poll. Here the bound is 1 s (concurrent.futures.wait is given 1 s) and 40 boards
    answer in 0.5 s each: 10 s of polls in all."""

    def test_the_board_poll_ends_at_its_bound_and_drops_the_polls_not_started(self):
        import concurrent.futures
        import passenger_net
        polled = []

        def call(method, path, body=None, timeout=45):
            time.sleep(0.5)
            polled.append((body or {}).get("params", {}).get("id"))
            return 200, json.dumps({"structuredContent": {"waiting": [], "fare_surge": 1.0}})
        gate = types.SimpleNamespace(call=call, q=lambda name: name)
        real_wait = concurrent.futures.wait
        concurrent.futures.wait = lambda futs, timeout=None, **k: real_wait(futs, timeout=1.0, **k)
        self.addCleanup(lambda: setattr(concurrent.futures, "wait", real_wait))
        data = tempfile.mkdtemp(prefix="stop-in-goal-pax-")
        self.addCleanup(shutil.rmtree, data, True)
        stations = ["base_%02d" % n for n in range(40)]
        started = time.monotonic()
        boards = passenger_net._refresh_boards_cache(gate, "test-liner", data, {"base_to_sys": {}},
                                                     {"scan_stations": stations, "dynamic_public_scan": False, "board_cache_ttl_s": 90})
        took = time.monotonic() - started
        MEASURED.append(("test_the_board_poll_ends_at_its_bound_and_drops_the_polls_not_started", "left after %.1f s" % took))
        self.assertLess(took, 3.0, "the poll waited %.1f s for every queued board" % took)
        self.assertLess(len(boards), len(stations))
        time.sleep(1.5)                                   # the two polls in flight end alone; nothing more starts
        self.assertLessEqual(len(polled), len(boards) + 4)


def tearDownModule():
    for name, what in MEASURED:
        print("measured: %s: %s" % (name, what), file=sys.stderr)


if __name__ == "__main__":
    unittest.main()
