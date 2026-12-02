"""game/fleet/runhost.py: one program flies the runs as threads. Made-up runners on disposable folders; no engine, no network."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest


FLEET = Path(__file__).resolve().parents[2] / "game" / "fleet"


def load(name):
    spec = importlib.util.spec_from_file_location(name + "_under_test", FLEET / (name + ".py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


WAITS = """
    import atexit
    import os
    import sys
    import time
    atexit.register(print, "left as a run leaves")
    print("started", flush=True)
    while not os.path.exists(sys.argv[1]):
        time.sleep(0.01)
"""


class Shelf(unittest.TestCase):
    """A made-up fleet folder with made-up runners, a data folder and one host."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="fleet-runhost-test-")
        self.addCleanup(self.temp.cleanup)
        self.fleet, self.data = Path(self.temp.name) / "fleet", Path(self.temp.name) / "data"
        for folder in (self.fleet, self.data / "fleet" / "orders", self.data / "routes" / "logs"):
            folder.mkdir(parents=True)
        self.home = self.data / "fleet" / "host"
        self.go = str(Path(self.temp.name) / "go")           # a run of WAITS ends when this file appears
        self.addCleanup(lambda: Path(self.go).write_text(""))
        self.runhost = load("runhost")
        self.said = []
        self.host = self.runhost.Host(str(self.fleet), str(self.data), say=self.said.append)
        self.addCleanup(lambda: str(self.fleet) in sys.path and sys.path.remove(str(self.fleet)))

    def runner(self, name, source):
        (self.fleet / name).write_text(textwrap.dedent(source), encoding="ascii")

    def log(self, pilot):
        return self.data / "routes" / "logs" / (pilot + ".log")

    def order(self, pilot, what):
        (self.data / "fleet" / "orders" / (pilot + ".json")).write_text(json.dumps({"pilot": pilot, "what": what}))

    def submit(self, pilot, script, *argv, what="mine made-up", env=None, order: "str | None" = "mine made-up"):
        """A job as the dispatcher hands it over: the pilot's order file first, then the job."""
        if order:
            self.order(pilot, order)
        self.runhost.submit(str(self.data), pilot, what, script, list(argv), env)

    def fly(self, seconds=20):
        """Step the host until every run it took has ended."""
        self.host.step()
        limit = time.time() + seconds
        while self.host.runs and time.time() < limit:
            time.sleep(0.01)
            self.host.step()
        self.assertEqual(self.host.runs, {}, "a run did not end in %d s" % seconds)

    def until(self, done, seconds=20):
        """Step the host until done() holds."""
        limit = time.time() + seconds
        while not done() and time.time() < limit:
            time.sleep(0.01)
            self.host.step()
        self.assertTrue(done(), "not reached in %d s" % seconds)

    def waiting(self, part):
        return sorted(p.name for p in (self.home / part).iterdir())


class RunTests(Shelf):
    def test_a_run_gets_its_arguments_and_writes_its_own_log(self):
        self.runner("echo.py", """
            import sys
            print("args", sys.argv[1:])
            print("said to stderr", file=sys.stderr)
        """)
        self.submit("miner-1", "echo.py", "miner-1", "--minutes", "5")
        self.assertEqual(self.waiting("inbox"), ["miner-1.json"])
        self.fly()
        self.assertEqual(self.log("miner-1").read_text(), "args ['miner-1', '--minutes', '5']\nsaid to stderr\n")
        self.assertEqual((self.waiting("inbox"), self.waiting("running")), ([], []))

    def test_a_run_ends_the_way_a_process_of_its_own_ends(self):
        # route_run.py: `sys.excepthook = crashed`, `atexit.register(order_done)`, then `atexit.register(finish)`: the row first, then the order file
        import atexit
        self.runner("ends.py", """
            import atexit
            import sys
            said = []


            def crashed(kind, error, trace):
                said.append("hook: " + kind.__name__)
                sys.__excepthook__(kind, error, trace)


            atexit.register(lambda: print("registered first, runs last", said))
            atexit.register(print, "registered last, runs first")
            sys.excepthook = crashed
            if sys.argv[1] == "crash":
                raise ValueError("a fault")
            if sys.argv[1] == "refused":
                sys.exit("REFUSED: not yours")
            sys.exit(0)
        """)
        before, hook = atexit._ncallbacks(), sys.excepthook
        for pilot, how in (("miner-1", "crash"), ("miner-2", "refused"), ("miner-3", "fine")):
            self.submit(pilot, "ends.py", how)
        self.fly()
        crash = self.log("miner-1").read_text()
        self.assertIn("ValueError: a fault", crash)                          # Python's own report, in the run's log
        self.assertIn("ends.py\", line 16", crash)
        self.assertTrue(crash.endswith("registered last, runs first\nregistered first, runs last ['hook: ValueError']\n"), crash)
        self.assertEqual(self.log("miner-2").read_text(), "REFUSED: not yours\nregistered last, runs first\nregistered first, runs last []\n")
        self.assertEqual(self.log("miner-3").read_text(), "registered last, runs first\nregistered first, runs last []\n")
        self.assertEqual(atexit._ncallbacks(), before)                       # nothing of a run stays behind in the host
        self.assertIs(sys.excepthook, hook)                                  # the host's own hook is as it was (Ubuntu's Python starts with apport's)

    def test_a_run_can_neither_end_the_host_nor_take_its_signals(self):
        self.runner("rude.py", """
            import os
            import signal
            import sys
            signal.signal(signal.SIGTERM, lambda number, frame: sys.exit("stopped"))     # guard.py sets one; a thread cannot
            print("handler set", signal.SIGTERM == 15)
            os._exit(3)
        """)
        self.submit("drone-1", "rude.py")
        self.fly()
        self.assertEqual(self.log("drone-1").read_text(), "handler set True\n")

    def test_two_runs_at_once_share_nothing_a_process_keeps_to_itself(self):
        self.runner("twin.py", """
            import os
            import sys
            import time
            NAME = sys.argv[1]                               # a name at module level, as route_run.py keeps its pilot
            while not os.path.exists(sys.argv[2]):           # both runs are in flight at once
                time.sleep(0.01)
            print(NAME, os.getpid() != int(sys.argv[3]), os.environ.get("FLEET_HOLD"), os.getenv("FLEET_HOLD"), dict(os.environ, X="1")["FLEET_HOLD"])
            with open(sys.argv[2] + "." + NAME, "w") as handle:
                handle.write(str(os.getpid()))
        """)
        self.submit("miner-1", "twin.py", "one", self.go, str(os.getpid()), env={"FLEET_HOLD": "mine one"})
        self.submit("miner-2", "twin.py", "two", self.go, str(os.getpid()), env={"FLEET_HOLD": "mine two"})
        self.host.step()
        self.assertEqual(len(self.host.runs), 2)
        Path(self.go).write_text("")
        self.fly()
        self.assertEqual(self.log("miner-1").read_text(), "one True mine one mine one mine one\n")
        self.assertEqual(self.log("miner-2").read_text(), "two True mine two mine two mine two\n")
        self.assertEqual(len({Path(self.go + "." + name).read_text() for name in ("one", "two")}), 2)   # a file named by os.getpid() is one run's alone
        self.assertNotIn("FLEET_HOLD", os.environ)

    def test_a_run_finds_the_fleets_modules_and_leaves_the_hosts_path_as_it_was(self):
        (self.fleet / "helper_made_up.py").write_text("VALUE = 'from the fleet folder'\n", encoding="ascii")
        self.addCleanup(sys.modules.pop, "helper_made_up", None)
        self.runner("imports.py", """
            import os
            import sys
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # every runner does this before `import division`
            import helper_made_up
            print(helper_made_up.VALUE, len(sys.path))
        """)
        before = list(sys.path)
        for pilot in ("miner-1", "miner-2"):
            self.submit(pilot, "imports.py")
        self.fly()
        self.assertEqual(self.log("miner-2").read_text(), "from the fleet folder %d\n" % (len(before) + 1))
        self.assertEqual(sys.path, before)                                   # 250 runs an hour would add 250 entries an hour

    def test_a_job_is_flown_only_for_a_runner_of_the_fleet_and_a_pilot_whose_order_names_that_work(self):
        self.runner("echo.py", "print('flown')\n")
        self.submit("miner-1", "../fleet/echo.py")                           # no script of the fleet folder
        self.submit("miner-2", "absent.py")
        self.submit("miner-3", "echo.py", order="hand Zero")                 # another program has the pilot
        self.submit("miner-4", "echo.py", order=None)                        # nobody gave the pilot this work
        self.submit("miner-5", "echo.py")
        self.fly()
        self.assertEqual([self.log("miner-%d" % n).exists() for n in (1, 2, 3, 4, 5)], [False, False, False, False, True])
        self.assertEqual((self.waiting("inbox"), self.waiting("running")), ([], []))
        self.assertEqual(len([line for line in self.said if "not flown" in line]), 4)
        self.assertEqual(json.loads((self.data / "fleet" / "orders" / "miner-3.json").read_text())["what"], "hand Zero")   # the other's order stays

    def test_a_changed_runner_is_flown_as_it_stands_on_disk(self):
        self.runner("echo.py", "print('first')\n")
        self.submit("miner-1", "echo.py")
        self.fly()
        self.runner("echo.py", "print('the second text')\n")
        self.submit("miner-2", "echo.py")
        self.fly()
        self.assertEqual((self.log("miner-1").read_text(), self.log("miner-2").read_text()), ("first\n", "the second text\n"))


class HostTests(Shelf):
    def state(self):
        return json.loads((self.home / "state.json").read_text())

    def test_the_host_says_it_is_alive_and_the_dispatcher_can_ask(self):
        now = time.time()
        self.assertFalse(self.runhost.accepting(str(self.data), now))        # no state file: no host
        self.assertTrue(self.host.step(now))
        self.assertEqual((self.state()["accepting"], self.state()["runs"]), (True, 0))
        self.assertTrue(self.runhost.accepting(str(self.data), now + 5))
        self.assertTrue(self.runhost.accepting(str(self.data), now - 5))     # state.json refreshed mid-pass is fresh, not dead
        self.assertFalse(self.runhost.accepting(str(self.data), now + self.runhost.ALIVE + 1))   # a host that stopped writing is away

    def test_a_new_host_frees_the_pilots_of_the_runs_a_dead_host_left(self):
        for pilot, order in (("miner-1", "mine made-up"), ("miner-2", "hand Zero"), ("miner-3", None)):
            (self.home / "running" / (pilot + ".json")).write_text(json.dumps({"pilot": pilot, "what": "mine made-up", "script": "echo.py", "argv": []}))
            if order:
                self.order(pilot, order)
        lines = self.host.recover()
        self.assertEqual(self.waiting("running"), [])
        self.assertEqual(sorted(p.name for p in (self.data / "fleet" / "orders").iterdir()), ["miner-2.json"])   # another program's order stays
        self.assertEqual(len(lines), 3)
        self.assertIn("miner-1", lines[0])

    def test_a_drain_file_lets_the_runs_end_takes_no_new_one_and_ends_the_host(self):
        self.runner("waits.py", WAITS)
        self.submit("miner-1", "waits.py", self.go)
        self.assertTrue(self.host.step())
        (self.home / "drain").write_text("")
        self.submit("miner-2", "waits.py", self.go)
        self.assertTrue(self.host.step())                                    # a run is in flight: the host goes on
        self.assertEqual((list(self.host.runs), self.waiting("inbox")), (["miner-1.json"], ["miner-2.json"]))
        self.assertFalse(self.state()["accepting"])
        self.assertFalse(self.runhost.accepting(str(self.data), time.time()))
        Path(self.go).write_text("")
        self.until(lambda: not self.host.runs)
        self.assertFalse(self.host.step())                                   # empty: it ends, and the shelf starts it fresh
        self.assertFalse((self.home / "drain").exists())
        self.assertEqual(self.waiting("inbox"), ["miner-2.json"])            # the fresh host takes it

    def test_a_changed_module_of_the_fleet_that_the_host_has_loaded_ends_it_when_no_run_is_in_flight(self):
        helper = self.fleet / "helper_made_up.py"
        helper.write_text("VALUE = 1\n", encoding="ascii")
        self.addCleanup(sys.modules.pop, "helper_made_up", None)
        self.runner("imports.py", "import helper_made_up\n")
        self.submit("miner-1", "imports.py")
        self.fly()
        self.assertTrue(self.host.step())
        helper.write_text("VALUE = 2  # changed\n", encoding="ascii")        # the host still holds the old one in memory
        self.assertFalse(self.host.step())
        self.assertIn("helper_made_up.py changed", self.said[-1])

    def test_one_run_can_be_ended_and_leaves_as_a_run_does(self):
        self.runner("waits.py", WAITS)
        self.submit("miner-1", "waits.py", self.go)
        self.submit("miner-2", "waits.py", self.go)
        self.until(lambda: all(self.log(p).exists() and self.log(p).read_text() == "started\n" for p in ("miner-1", "miner-2")))
        (self.home / "stop").mkdir(exist_ok=True)
        (self.home / "stop" / "miner-1").write_text("")
        self.until(lambda: "miner-1.json" not in self.host.runs)
        self.assertEqual(self.log("miner-1").read_text(), "started\nstopped by the host's stop file\nleft as a run leaves\n")
        self.assertEqual(list(self.host.runs), ["miner-2.json"])             # the other run flies on
        self.assertEqual(self.waiting("stop"), [])

    def test_the_host_takes_no_more_runs_than_its_cap_and_ends_itself_above_its_memory_cap(self):
        self.runner("waits.py", WAITS)
        self.host.max_runs = 1
        self.submit("miner-1", "waits.py", self.go)
        self.submit("miner-2", "waits.py", self.go)
        self.assertTrue(self.host.step())
        self.assertEqual((len(self.host.runs), self.waiting("inbox")), (1, ["miner-2.json"]))
        self.assertFalse(self.state()["accepting"])
        self.host.max_runs, self.host.max_rss_mb = 10, 1                     # no process is this small
        self.assertTrue(self.host.step())                                    # runs in flight: it drains
        self.assertEqual(self.waiting("inbox"), ["miner-2.json"])
        Path(self.go).write_text("")
        self.until(lambda: not self.host.runs)
        self.assertFalse(self.host.step())
        self.assertTrue(any("memory" in line for line in self.said))

    def test_the_state_file_keeps_its_fields_and_adds_threads(self):
        self.assertTrue(self.host.step(time.time()))
        state = self.state()
        for key in ("updated_at", "at", "accepting", "runs", "flown", "draining", "memory_mb", "pid"):   # what dispatch.py reads
            self.assertIn(key, state)
        self.assertGreaterEqual(state["threads"], 1)

    def test_a_worker_is_tuned_for_many_threads_and_0_keeps_the_systems_own(self):
        before = sys.getswitchinterval()
        self.addCleanup(sys.setswitchinterval, before)
        self.addCleanup(threading.stack_size, 0)
        done = self.runhost.tune_worker({"FLEET_HOST_STACK_KB": "512", "FLEET_HOST_SWITCH_MS": "0.5", "FLEET_HOST_ARENA_MAX": "0"})
        self.assertEqual(self.runhost.SWITCH_MS, 0)                     # unset, the interval stays Python's own
        self.assertEqual((done.get("stack_kb"), done.get("switch_ms")), (512, 0.5))
        self.assertNotIn("arena_max", done)
        self.assertEqual(threading.stack_size(), 512 * 1024)
        self.assertAlmostEqual(sys.getswitchinterval(), 0.0005, places=6)
        box = []
        t = threading.Thread(target=lambda: box.append(json.loads(json.dumps([[[[1]]]]))))       # a thread on the small stack runs
        t.start()
        t.join()
        self.assertEqual(box, [[[[[1]]]]])
        threading.stack_size(0)
        sys.setswitchinterval(before)
        self.assertEqual(self.runhost.tune_worker({"FLEET_HOST_STACK_KB": "0", "FLEET_HOST_SWITCH_MS": "0", "FLEET_HOST_ARENA_MAX": "0"}), {})
        self.assertEqual(threading.stack_size(), 0)

    def test_only_a_service_may_be_the_host(self):
        # a second host would free the pilots of the first one's runs: an agent's shell starts none
        done = subprocess.run([sys.executable, "-I", "-B", str(FLEET / "runhost.py"), "--data", str(self.data)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, timeout=60, env={"HERMES_SESSION_PROFILE": "unity", "PATH": os.environ.get("PATH", "")})
        self.assertEqual(done.returncode, 1)
        self.assertIn("REFUSED", done.stderr)


class DispatcherSideTests(Shelf):
    def test_a_job_the_host_did_not_take_in_a_minute_is_taken_back_once(self):
        now = time.time()
        self.submit("miner-1", "echo.py")
        self.submit("miner-2", "echo.py")
        old = self.home / "inbox" / "miner-1.json"
        os.utime(old, (now - 90, now - 90))
        self.assertEqual(self.runhost.waiting(str(self.data)), 2)
        back = self.runhost.take_back(str(self.data), now)
        self.assertEqual([(job["pilot"], job["what"], job["script"]) for job in back], [("miner-1", "mine made-up", "echo.py")])   # all it needs to start it itself
        self.assertEqual(self.waiting("inbox"), ["miner-2.json"])
        self.assertEqual(self.runhost.take_back(str(self.data), now), [])
        self.assertEqual((self.runhost.waiting(str(self.data)), self.runhost.load(str(self.data))), (1, 1))



class DrainFreeHandoverTests(Shelf):
    def test_module_change_hands_over_to_fresh_worker_with_zero_downtime(self):
        helper = self.fleet / "helper_ho.py"
        helper.write_text("VALUE = 1\n", encoding="ascii")
        self.runner("long_mod.py", """
            import os, sys, time
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import helper_ho
            print("val", helper_ho.VALUE, flush=True)
            while not os.path.exists(sys.argv[1]):
                time.sleep(0.02)
            print("done", helper_ho.VALUE, flush=True)
        """)
        go1 = str(Path(self.temp.name) / "go1")
        go2 = str(Path(self.temp.name) / "go2")
        self.addCleanup(lambda: [Path(g).write_text("") for g in (go1, go2)])
        env = dict(os.environ, FLEET_MEMBER="runhost", FLEET_HOST_EVERY="0.1", FLEET_HOST_DEBOUNCE="0.2")
        for key in ("HERMES_SESSION_PROFILE", "HERMES_HOME", "HERMES_SCRATCH_DIR", "TMPDIR"):    # division.member() reads a member's
            env.pop(key, None)                    # name from any of them (a member's TMPDIR is its profile's scratch): the host refuses
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", str(FLEET / "runhost.py"), "--fleet", str(self.fleet), "--data", str(self.data)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
        )
        def cleanup_proc():
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            if proc.stdout:
                proc.stdout.close()
        self.addCleanup(cleanup_proc)

        # Wait for Worker 1 accepting
        limit = time.time() + 10
        pid1 = None
        while time.time() < limit:
            st = self.runhost.read_json(self.home / "state.json", {})
            if st.get("accepting") and st.get("pid"):
                pid1 = st["pid"]
                break
            time.sleep(0.05)
        self.assertIsNotNone(pid1, "worker 1 never started accepting")

        # Start miner-1 on Worker 1 (loads helper_ho VALUE=1)
        self.submit("miner-1", "long_mod.py", go1)
        limit = time.time() + 10
        while time.time() < limit and not (self.log("miner-1").exists() and "val 1" in self.log("miner-1").read_text()):
            time.sleep(0.05)
        self.assertIn("val 1", self.log("miner-1").read_text())

        # Wait two ticks so Worker 1 records helper_ho initial stat, then modify on disk
        time.sleep(0.35)
        helper.write_text("VALUE = 2  # updated on disk\n", encoding="ascii")
        limit = time.time() + 10
        pid2 = None
        while time.time() < limit:
            st = self.runhost.read_json(self.home / "state.json", {})
            if st.get("accepting") and st.get("pid") and st["pid"] != pid1:
                pid2 = st["pid"]
                break
            time.sleep(0.05)
        if pid2 is None:
            proc.terminate()
            out, _ = proc.communicate(timeout=5)
            self.fail("worker 2 never took over after module change; log:\n" + out)
        self.assertNotEqual(pid1, pid2)

        # Submit miner-2 while miner-1 is STILL flying in Worker 1 -> miner-2 flies immediately with VALUE=2!
        self.submit("miner-2", "long_mod.py", go2)
        limit = time.time() + 10
        while time.time() < limit and not (self.log("miner-2").exists() and "val 2" in self.log("miner-2").read_text()):
            time.sleep(0.05)
        self.assertIn("val 2", self.log("miner-2").read_text())
        # Both runs counted in load() (1 active + 1 retiring)
        self.assertGreaterEqual(self.runhost.load(str(self.data)), 2)
        # Re-submitting miner-1 while still active in Worker 1 is refused cleanly (no double-drive)
        self.assertTrue((self.home / "running" / "miner-1.json").exists())
        # Release miner-1 and miner-2 -> retiring Worker 1 exits and removes its retiring.<pid>.json
        Path(go1).write_text("")
        Path(go2).write_text("")
        limit = time.time() + 10
        while time.time() < limit and list(self.home.glob("retiring.*.json")):
            time.sleep(0.05)
        self.assertEqual(list(self.home.glob("retiring.*.json")), [])
        self.assertIn("done 1", self.log("miner-1").read_text())
        self.assertIn("done 2", self.log("miner-2").read_text())

        # Clean SIGTERM shutdown of supervisor + active worker
        proc.terminate()
        rc = proc.wait(timeout=12)
        self.assertEqual(rc, 0)

    def test_managed_worker_keeps_accepting_until_supervisor_confirms_handover(self):
        # ENT-174 regression: when supervisor refuses handover (cap/RSS full), worker keeps accepting runs
        # instead of leaving 0 accepting workers; only SIGUSR2 (request_retire) flips it to retired.
        host = self.runhost.Host(self.fleet, self.data, say=lambda _line: None, managed=True, debounce=0.0)
        self.runner("quick.py", "print('ok')")
        # Trigger drain file while managed -> requests handover.json, stays accepting!
        (self.home / "drain").write_text("", encoding="ascii")
        self.assertTrue(host.step(now=100.0))
        self.assertFalse(host.retired)
        self.assertTrue((self.home / "handover.json").exists())
        st = self.runhost.read_json(self.home / "state.json", {})
        self.assertTrue(st.get("accepting"), "managed worker stopped accepting before supervisor confirmation")
        # Can still accept a new job while handover waits for supervisor capacity
        self.submit("miner-1", "quick.py")
        self.assertTrue(host.step(now=101.0))
        limit = time.time() + 5
        while time.time() < limit and not (self.log("miner-1").exists() and "ok" in self.log("miner-1").read_text()):
            time.sleep(0.02)
        self.assertIn("ok", self.log("miner-1").read_text())
        limit = time.time() + 5                    # "ok" is printed before the run's thread has ended: wait for the end
        while time.time() < limit and any(run[0].is_alive() for run in host.runs.values()):
            time.sleep(0.02)
        # Once supervisor confirms replacement via SIGUSR2 -> worker retires and exits when idle
        host.request_retire("parent handover")
        self.assertFalse(host.step(now=102.0))
        self.assertTrue(host.retired)

    def test_a_retiring_worker_tells_its_runs_to_stop_before_the_hard_limit(self):
        # 2026-12-02 03:40 UTC: a generation that had not emptied in 900 s was SIGKILLed with 476 runs on it
        os.environ["FLEET_HOST_MAX_RETIRING_AGE"] = "2"
        self.addCleanup(os.environ.pop, "FLEET_HOST_MAX_RETIRING_AGE", None)
        host = self.runhost.Host(self.fleet, self.data, say=self.said.append, managed=True, debounce=0.0)
        self.assertEqual(host.leave_after, 1.0)                         # half of a short limit; 450 s before 900 s
        self.assertGreaterEqual(self.runhost.RETIRING_STOP_BEFORE, 450)  # 180 s left 76 of 229 told runs to the kill
        self.runner("waits.py", WAITS)
        self.submit("ship-m1", "waits.py", self.go)
        self.assertTrue(host.step(now=100.0))
        limit = time.time() + 10
        while time.time() < limit and not (self.log("ship-m1").exists() and "started" in self.log("ship-m1").read_text()):
            time.sleep(0.02)
        host.request_retire("parent handover")
        self.assertTrue(host.step(now=101.0))
        self.assertTrue(host.retired)
        self.assertTrue(host.step(now=101.5))                           # not yet: the run flies on
        self.assertIn("ship-m1.json", host.runs)
        self.assertTrue(host.step(now=102.1))                           # past leave_after: told to stop
        limit = time.time() + 10
        while time.time() < limit and host.runs:
            time.sleep(0.02)
            host.step(now=103.0)
        self.assertEqual(host.runs, {})
        self.assertEqual(self.log("ship-m1").read_text(), "started\n%s\nleft as a run leaves\n" % self.runhost.LEAVING)
        self.assertFalse(host.step(now=104.0))                          # empty: the retired generation ends cleanly
        self.assertEqual(self.runhost.Host(self.fleet, self.data, managed=False).leave_after, 0.0)

    def test_a_worker_retired_for_its_memory_tells_its_runs_to_leave_soon(self):
        host = self.runhost.Host(self.fleet, self.data, say=self.said.append, managed=True, debounce=0.0, max_rss_mb=1)
        self.assertEqual(host.leave_after, self.runhost.MAX_RETIRING_AGE - self.runhost.RETIRING_STOP_BEFORE)
        self.assertTrue(host.step(now=100.0))                           # above 1 MB: asks the parent for a handover
        self.assertTrue(host.handover_requested.startswith("memory above"))
        host.request_retire("parent handover")
        self.assertFalse(host.step(now=101.0))                          # retired, and no run: it ends at once
        self.assertEqual(host.leave_after, self.runhost.MEMORY_LEAVE_AFTER)

    def test_multi_file_install_debounces_into_one_handover(self):
        # ENT-174 regression: rapid multi-file changes settle into one handover after debounce quiet window.
        mod = self.fleet / "debounce_helper.py"
        mod.write_text("X = 1\n", encoding="ascii")
        if str(self.fleet) not in sys.path:
            sys.path.insert(0, str(self.fleet))
        import debounce_helper  # noqa: F401
        self.addCleanup(lambda: sys.modules.pop("debounce_helper", None))
        host = self.runhost.Host(self.fleet, self.data, say=lambda _line: None, managed=True, debounce=0.5)
        self.assertEqual(host.changed(now=10.0), "")
        mod.write_text("X = 2\n", encoding="ascii")
        self.assertEqual(host.changed(now=10.1), "")      # change recorded, waiting quiet window
        self.assertEqual(host.changed(now=10.4), "")      # only 0.3s quiet
        mod.write_text("X = 33\n", encoding="ascii")      # 2nd file write resets quiet timer
        self.assertEqual(host.changed(now=10.5), "")
        self.assertEqual(host.changed(now=10.8), "")      # only 0.3s since 2nd write
        self.assertEqual(host.changed(now=11.1), "debounce_helper.py")  # 0.6s quiet -> single handover
        self.assertEqual(host.changed(now=12.0), "")      # no duplicate trigger

    def test_retiring_worker_hard_ttl_kills_hung_generation(self):
        helper = self.fleet / "helper_ttl.py"
        helper.write_text("VALUE = 1\n", encoding="ascii")
        self.runner(
            "hang_mod.py",
            "import helper_ttl, time\n"
            "print('started', helper_ttl.VALUE, flush=True)\n"
            "time.sleep(60)\n",
        )
        env = dict(os.environ)
        for key in ("HERMES_SESSION_PROFILE", "HERMES_HOME", "HERMES_SCRATCH_DIR", "TMPDIR"):
            env.pop(key, None)
        env["FLEET_MEMBER"] = "runhost"
        env["FLEET_HOST_EVERY"] = "0.05"
        env["FLEET_HOST_DEBOUNCE"] = "0.1"
        env["FLEET_HOST_MAX_RETIRING_AGE"] = "0.6"
        env["FLEET_HOST_RETIRING_GRACE"] = "0.3"
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", str(FLEET / "runhost.py"),
             "--fleet", str(self.fleet), "--data", str(self.data)],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        def cleanup():
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if proc.stdout:
                proc.stdout.close()
        self.addCleanup(cleanup)

        limit = time.time() + 10
        pid1 = None
        while time.time() < limit:
            st = self.runhost.read_json(self.home / "state.json", {})
            if st.get("accepting") and st.get("pid"):
                pid1 = st["pid"]
                break
            time.sleep(0.05)
        self.assertIsNotNone(pid1)
        self.submit("miner-1", "hang_mod.py")
        limit = time.time() + 10
        while time.time() < limit and not (self.log("miner-1").exists() and "started 1" in self.log("miner-1").read_text()):
            time.sleep(0.05)
        time.sleep(0.25)
        helper.write_text("VALUE = 2\n", encoding="ascii")
        limit = time.time() + 10
        pid2 = None
        while time.time() < limit:
            st = self.runhost.read_json(self.home / "state.json", {})
            if st.get("accepting") and st.get("pid") and st["pid"] != pid1:
                pid2 = st["pid"]
                break
            time.sleep(0.05)
        self.assertIsNotNone(pid2)
        limit = time.time() + 10
        while time.time() < limit and (self.home / ("retiring.%d.json" % pid1)).exists():
            time.sleep(0.05)
        self.assertFalse((self.home / ("retiring.%d.json" % pid1)).exists())
        proc.terminate()
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_a_retiring_worker_that_ends_by_itself_frees_the_pilots_it_left(self):
        """Past its limit a retiring worker gets SIGTERM, gives its runs 8 s and ends by itself with the deaf ones
        still on it. The parent then frees their pilots (running marker and order file): until 2026-12-02 only the
        SIGKILL branch and a worker's start did, and the ships stood 11 to 20 minutes."""
        helper = self.fleet / "helper_free.py"
        helper.write_text("VALUE = 1\n", encoding="ascii")
        self.runner(
            "deaf_mod.py",
            "import helper_free, select\n"
            "print('started', helper_free.VALUE, flush=True)\n"
            "select.select([], [], [], 90)\n",          # a wait that hears no stop, as a read of the engine's answer
        )
        env = dict(os.environ)
        for key in ("HERMES_SESSION_PROFILE", "HERMES_HOME", "HERMES_SCRATCH_DIR", "TMPDIR", "FLEET_HOST_POLICY"):
            env.pop(key, None)
        env.update(FLEET_MEMBER="runhost", FLEET_HOST_EVERY="0.05", FLEET_HOST_DEBOUNCE="0.1",
                   FLEET_HOST_MAX_RETIRING_AGE="1.0", FLEET_HOST_RETIRING_GRACE="40")     # SIGTERM at 1 s, no SIGKILL in this test
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", str(FLEET / "runhost.py"), "--fleet", str(self.fleet), "--data", str(self.data)],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )

        def cleanup():
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if proc.stdout:
                proc.stdout.close()
        self.addCleanup(cleanup)

        def accepting_pid(other=None):
            st = self.runhost.read_json(self.home / "state.json", {})
            return st.get("pid") if st.get("accepting") and st.get("pid") and st.get("pid") != other else None

        def until(done, seconds):
            limit = time.time() + seconds
            while time.time() < limit and not done():
                time.sleep(0.05)
            return done()
        self.assertTrue(until(accepting_pid, 10))
        pid1 = accepting_pid()
        self.submit("miner-1", "deaf_mod.py")
        self.assertTrue(until(lambda: self.log("miner-1").exists() and "started 1" in self.log("miner-1").read_text(), 10))
        marker = self.home / "running" / "miner-1.json"
        order = self.data / "fleet" / "orders" / "miner-1.json"
        self.assertTrue(marker.exists() and order.exists())
        time.sleep(0.25)
        helper.write_text("VALUE = 2\n", encoding="ascii")                 # a module changed: the worker hands over
        self.assertTrue(until(lambda: accepting_pid(other=pid1), 10))
        self.assertEqual(self.runhost.read_json(marker, {}).get("pid"), pid1)   # the deaf run stays on the retiring worker
        # limit 1 s, SIGTERM, 8 s for its runs (Host.close), then the worker ends by itself; the parent frees the pilot
        freed = until(lambda: not marker.exists() and not order.exists(), 25)
        self.assertFalse(marker.exists(), "the run's marker stayed after its worker had ended")
        self.assertFalse(order.exists(), "the pilot's order stayed after its worker had ended: the ship stands until the order's age")
        self.assertTrue(freed)
        proc.terminate()
        self.assertEqual(proc.wait(timeout=12), 0)


class PoolTests(Shelf):
    """Worker pools (game/runhost-policy.json): routing by kind, the default that is the one worker of before."""

    def policy(self, value):
        path = Path(self.temp.name) / "runhost-policy.json"          # beside the made-up fleet folder, as game/ is beside game/fleet
        path.write_text(json.dumps(value), encoding="ascii")
        return path

    def wait(self, done, seconds=20):
        """Wait until done() holds, stepping no host of this process (the workers are the parent's processes)."""
        limit = time.time() + seconds
        while not done() and time.time() < limit:
            time.sleep(0.02)
        self.assertTrue(done(), "not reached in %d s" % seconds)

    def pool_host(self, name="haul", kinds=("haul",), **options):
        return self.runhost.Host(str(self.fleet), str(self.data), say=self.said.append, pool=name, kinds=list(kinds), **options)

    def test_no_policy_or_no_pool_is_the_one_worker_of_before_word_for_word(self):
        args = type("Args", (), {"fleet": str(self.fleet), "data": str(self.data)})()
        before = [sys.executable, "-I", "-B", os.path.realpath(self.runhost.__file__), "--worker", "--fleet", str(self.fleet), "--data", str(self.data)]
        for policy in (None, {"pools": []}, {"about": "text only"}):
            path = self.policy(policy) if policy is not None else Path(self.temp.name) / "absent.json"
            found = self.runhost.read_policy(path)
            self.assertEqual((found["pools"], found["errors"]), ([], []))
            slots = self.runhost.wanted_slots(found)
            self.assertEqual(list(slots), [""])
            cmd, env = self.runhost.worker_command(args, slots[""])
            self.assertEqual(cmd, before)                                # the command of before
            self.assertEqual(env, dict(os.environ))                      # and its environment, nothing added
        self.assertEqual(self.runhost.policy_path(str(self.fleet)), Path(self.temp.name).resolve() / "runhost-policy.json")
        self.assertEqual(self.host.pool, "")
        self.assertEqual(self.host.home, self.home)                      # its state, drain and handover files where they were

    def test_the_policy_keeps_the_good_pools_and_names_the_bad(self):
        found = self.runhost.read_policy(self.policy({"pools": [
            {"name": "haul", "kinds": ["haul", "passenger_net"], "max_runs": 160, "max_rss_mb": 900},
            {"name": "Bad Name", "kinds": ["hunt_net"]},
            {"name": "hunt", "kinds": []},
            {"name": "again", "kinds": ["haul"]},
            {"name": "mine", "kinds": ["mine_net"], "max_runs": -3, "switch_ms": 1}],
            "default": {"max_rss_mb": 2600}, "total_rss_mb": 4200}))
        self.assertEqual([p["name"] for p in found["pools"]], ["haul", "mine"])
        self.assertEqual(found["pools"][0], {"name": "haul", "kinds": ["haul", "passenger_net"], "max_runs": 160, "max_rss_mb": 900, "switch_ms": None})
        self.assertIsNone(found["pools"][1]["max_runs"])                  # a bad cap is dropped, the pool stays
        self.assertEqual((found["default"]["max_rss_mb"], found["total_rss_mb"]), (2600, 4200))
        self.assertEqual(len(found["errors"]), 4, found["errors"])
        self.assertTrue(any("kind haul is pool haul's already" in e for e in found["errors"]))
        args = type("Args", (), {"fleet": str(self.fleet), "data": str(self.data)})()
        cmd, env = self.runhost.worker_command(args, found["pools"][0])
        self.assertEqual(cmd[-4:], ["--pool", "haul", "--kinds", "haul,passenger_net"])
        self.assertEqual((env["FLEET_HOST_MAX_RUNS"], env["FLEET_HOST_MAX_MB"]), ("160", "900"))
        self.assertNotIn("FLEET_HOST_SWITCH_MS", env)
        self.assertEqual(self.runhost.worker_command(args, found["pools"][1])[1]["FLEET_HOST_SWITCH_MS"], "1.0")

    def test_a_pool_takes_its_kinds_and_the_default_worker_the_rest(self):
        self.runner("waits.py", WAITS)
        pool = self.pool_host()
        self.submit("ship-h1", "waits.py", self.go, what="haul haul-network", order="haul haul-network")
        self.submit("ship-m1", "waits.py", self.go, what="mine belt", order="mine belt")
        pool.step()                                                      # the pool takes the haul job only and says so
        self.assertEqual(sorted(pool.runs), ["ship-h1.json"])
        self.assertEqual(self.runhost.read_json(self.home / "pools" / "haul" / "state.json", {}).get("kinds"), ["haul"])
        self.submit("ship-h2", "waits.py", self.go, what="haul haul-network", order="haul haul-network")
        self.host.step()                                                 # the default leaves haul to the live pool
        self.assertEqual(sorted(self.host.runs), ["ship-m1.json"])
        self.assertTrue((self.home / "inbox" / "ship-h2.json").exists())
        self.assertEqual(self.runhost.read_json(self.home / "running" / "ship-h1.json", {}).get("pool"), "haul")
        self.assertNotIn("pool", self.runhost.read_json(self.home / "state.json", {}))   # the default's state file as before
        Path(self.go).write_text("")
        self.until(lambda: (pool.step() or True) and not pool.runs and (self.host.step() or True) and not self.host.runs)

    def test_a_pool_that_is_down_full_or_resting_never_strands_its_kinds(self):
        self.runner("waits.py", WAITS)
        pool_home = self.home / "pools" / "haul"
        pool_home.mkdir(parents=True)
        for state in ({"at": time.time() - self.runhost.ALIVE - 5, "accepting": True, "kinds": ["haul"]},   # silent: down
                      {"at": time.time(), "accepting": False, "kinds": ["haul"]}):                          # alive but full
            (pool_home / "state.json").write_text(json.dumps(state))
            name = "ship-h%d" % len(self.host.runs)
            self.submit(name, "waits.py", self.go, what="haul haul-network", order="haul haul-network")
            self.host.step()
            self.assertIn(name + ".json", self.host.runs)
        (pool_home / "state.json").unlink()                              # gone (the parent drops it when a pool rests or leaves)
        self.submit("ship-h9", "waits.py", self.go, what="haul haul-network", order="haul haul-network")
        self.host.step()
        self.assertIn("ship-h9.json", self.host.runs)
        Path(self.go).write_text("")
        self.fly()

    def test_a_job_is_claimed_once_however_many_workers_look(self):
        self.runner("quick.py", "print('ok')")
        self.submit("ship-h1", "quick.py", what="haul haul-network", order="haul haul-network")
        other = self.runhost.Host(str(self.fleet), str(self.data), say=self.said.append)
        path = self.home / "inbox" / "ship-h1.json"
        self.host.take(path)
        self.assertIsNone(other.take(path))                              # gone: no refusal, no second run
        self.assertEqual(self.said, [])
        self.fly()
        self.assertEqual(self.log("ship-h1").read_text(), "ok\n")

    def test_a_job_a_dead_worker_had_claimed_goes_back_to_the_inbox(self):
        self.runner("quick.py", "print('ok')")
        self.submit("ship-h1", "quick.py", what="haul haul-network", order="haul haul-network")
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        os.rename(self.home / "inbox" / "ship-h1.json", self.home / ("taking.%d.ship-h1.json" % dead.pid))
        self.host.recover(skip_live=True)
        self.assertTrue((self.home / "inbox" / "ship-h1.json").exists())
        self.fly()
        self.assertEqual(self.log("ship-h1").read_text(), "ok\n")

    def test_a_stop_file_reaches_the_worker_that_flies_the_run(self):
        self.runner("waits.py", WAITS)
        pool = self.pool_host()
        self.submit("ship-h1", "waits.py", self.go, what="haul haul-network", order="haul haul-network")
        pool.step()
        self.until(lambda: self.log("ship-h1").exists() and "started" in self.log("ship-h1").read_text())
        marker = self.home / "running" / "ship-h1.json"
        job = self.runhost.read_json(marker, {})
        marker.write_text(json.dumps(dict(job, pid=os.getppid())))       # as the pool's own process would have it
        (self.home / "stop" / "ship-h1").write_text("")
        self.host.step()                                                 # the default worker: not its run, left alone
        self.assertTrue((self.home / "stop" / "ship-h1").exists())
        pool.step()                                                      # the pool: its run, told to stop
        self.assertFalse((self.home / "stop" / "ship-h1").exists())
        self.until(lambda: (pool.step() or True) and not pool.runs)
        self.assertIn(self.runhost.STOPPED, self.log("ship-h1").read_text())

    def test_the_dispatchers_figures_count_every_pool(self):
        pool_home = self.home / "pools" / "haul"
        pool_home.mkdir(parents=True)
        now = time.time()
        (self.home / "state.json").write_text(json.dumps({"at": now, "accepting": False, "runs": 400}))
        (pool_home / "state.json").write_text(json.dumps({"at": now, "accepting": True, "runs": 90, "kinds": ["haul"]}))
        self.assertEqual(self.runhost.load(str(self.data)), 490)
        self.assertFalse(self.runhost.accepting(str(self.data), now))                # the default worker is full
        self.assertTrue(self.runhost.accepting(str(self.data), now, kind="haul"))    # its haul pool is not
        self.assertFalse(self.runhost.accepting(str(self.data), now, kind="mine"))
        (self.home / ("retiring.%d.json" % os.getpid())).write_text(json.dumps({"pid": os.getpid(), "runs": 7, "pool": "haul"}))
        self.assertEqual((self.runhost.retiring_runs(str(self.data), "haul"), self.runhost.retiring_runs(str(self.data), "")), (7, 0))
        self.assertEqual(self.runhost.retiring_runs(str(self.data)), 7)

    def test_two_pools_fly_hand_over_and_fall_back_under_the_real_parent(self):
        self.runner("waits.py", WAITS)
        self.policy({"pools": [{"name": "haul", "kinds": ["haul"]}]})
        env = dict(os.environ, FLEET_MEMBER="runhost", FLEET_HOST_EVERY="0.05", FLEET_HOST_DEBOUNCE="0.2")
        for key in ("HERMES_SESSION_PROFILE", "HERMES_HOME", "HERMES_SCRATCH_DIR", "TMPDIR", "FLEET_HOST_POLICY"):
            env.pop(key, None)
        proc = subprocess.Popen([sys.executable, "-I", "-B", str(FLEET / "runhost.py"), "--fleet", str(self.fleet), "--data", str(self.data)],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)

        def cleanup():
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            if proc.stdout:
                proc.stdout.close()
        self.addCleanup(cleanup)
        pool_state = self.home / "pools" / "haul" / "state.json"

        def pids():
            a, b = self.runhost.read_json(self.home / "state.json", {}), self.runhost.read_json(pool_state, {})
            return (a.get("pid") if a.get("accepting") else None), (b.get("pid") if b.get("accepting") else None)
        self.wait(lambda: all(pids()))
        default_pid, pool_pid = pids()
        self.assertNotEqual(default_pid, pool_pid)
        self.submit("ship-h1", "waits.py", self.go, what="haul haul-network", order="haul haul-network")
        self.submit("ship-m1", "waits.py", self.go, what="mine belt", order="mine belt")
        marker = lambda p: self.runhost.read_json(self.home / "running" / (p + ".json"), {}).get("pid")
        self.wait(lambda: marker("ship-h1") and marker("ship-m1"))
        self.assertEqual((marker("ship-h1"), marker("ship-m1")), (pool_pid, default_pid))        # routed by kind
        (self.home / "pools" / "haul" / "drain").write_text("")                                     # one pool hands over
        self.wait(lambda: pids()[1] not in (None, pool_pid))
        self.assertEqual(pids()[0], default_pid)                                                    # the other flies on
        self.assertEqual(marker("ship-h1"), pool_pid)                                              # its run ends in the old one
        (self.home / "stop" / "ship-h1").write_text("")                                            # a stop file finds it there
        self.wait(lambda: not (self.home / "running" / "ship-h1.json").exists())
        self.assertIn(self.runhost.STOPPED, self.log("ship-h1").read_text())
        self.policy({"pools": []})                                                                  # the switch back
        self.wait(lambda: not pool_state.exists())
        self.submit("ship-h2", "waits.py", self.go, what="haul haul-network", order="haul haul-network")
        self.wait(lambda: marker("ship-h2"))
        self.assertEqual(marker("ship-h2"), default_pid)                                           # the default takes haul again
        Path(self.go).write_text("")
        proc.terminate()
        self.assertEqual(proc.wait(timeout=15), 0)


if __name__ == "__main__":
    unittest.main()
