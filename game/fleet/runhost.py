#!/usr/bin/env python3
"""runhost.py -- one program that flies the runs the dispatcher starts, each run as a thread instead of a process.

WHAT: a runner (mine.py, route_run.py, hunt.py, census.py, guard.py) waits most of its time: for a
      goal, for a mining loop, for a herd. As a process of its own each waiting run holds about
      13 MB; as a thread of this program under 1 MB (measured in the unit's sandbox). The
      dispatcher hands a run over as a job file; this program flies it with the runner's own
      script, read from disk for every run, and nothing in a runner is changed for it.
        data/fleet/host/inbox/<pilot>.json     a run that waits to be taken (written by dispatch.py)
        data/fleet/host/running/<pilot>.json   a run in flight: pilot, what, script, arguments, since when
        data/fleet/host/state.json             alive, accepting, how many runs; rewritten every few seconds
        data/fleet/host/stop/<pilot>           touch it to end that pilot's run (it leaves as a run leaves)
        data/fleet/host/drain                  touch it to let the runs in flight end, take no new one, and
                                               start fresh; meanwhile the dispatcher starts processes
      Which kinds of run are hosted is the dispatcher's: data/fleet/hosting.json (see dispatch.py).
      Worker pools (game/runhost-policy.json, read by the parent at start and again when the file changes; no file or
      "pools": [] is the one worker of before, word for word): each pool is a worker process of its own for the route
      kinds it names, so planners of different kinds no longer share one interpreter lock or one heap:
        {"pools": [{"name": "haul", "kinds": ["haul"], "max_runs": 160, "max_rss_mb": 700}],
         "default": {"max_rss_mb": 2400}, "total_rss_mb": 3800}       (a pool may set "switch_ms": an experiment)
        data/fleet/host/pools/<pool>/state.json   a pool worker's state (with its kinds); its handover.json, drain
      inbox/, running/ and stop/ stay shared: a job is claimed by a rename, a stop file is read by every worker and
      acted on by the one that flies the run. The default worker takes every job but those of a kind whose pool
      worker is alive and accepting, so a pool that is down, resting or full never strands its kinds.
RULES:
  - A run sees what a process of its own would see: its arguments, its log (data/routes/logs/<pilot>.log),
    its own exit list (atexit), its own sys.excepthook, its own environment and a number of its own for
    os.getpid(). os._exit and a signal handler of a run end and catch nothing of the host.
  - A job is flown only when its script is a script of the fleet folder and the pilot's order file names
    that work: the dispatcher writes the order first. A job for a pilot whose last run has not ended is
    not flown, and that old run is told to stop. Two programs never drive one pilot.
  - A run is told to stop at its next sleep: it ends as a runner ends on a signal (guard.py writes its
    row), then its exit list runs.
  - When this program starts it frees the pilots of the runs a dead host left (their order files, when
    they still name that work): the dispatcher gives them work again, and stops an engine loop left behind.
  - A module of the fleet folder that this program has loaded (division.py) and this file itself are
    watched: when one changes on disk the host drains and ends, and the shelf starts it with the new text.
    A runner's script needs none of that: the next run reads it.
  - Above its cap of runs it takes no more; above its cap of memory it drains and starts fresh.
  - A worker generation that retires (a handover) tells its runs to stop RETIRING_STOP_BEFORE seconds before its
    hard limit, so they end as a run ends (row written, order freed) instead of dying with it; one that retires for
    its memory tells them after MEMORY_LEAVE_AFTER seconds: its memory is what the container lacks.
  - A worker is tuned for hundreds of threads before its first run (tune_worker): thread stacks of STACK_KB and at
    most ARENA_MAX malloc arenas; FLEET_HOST_STACK_KB and FLEET_HOST_ARENA_MAX change them, FLEET_HOST_SWITCH_MS sets
    the interpreter's switch interval (0 or unset: the system's own, as SWITCH_MS).
  - Only a service is the host, and only one: a second one ends at once.
  - It sends no command to the game itself: the runs do, through the engine's gate, as before.
WHY:  247 waiting runner processes filled the services' container (4 GB, killed whole on 2026-11-16
      20:50 UTC, every run in flight lost) while together they used a tenth of one core.
      2026-12-02, measured in the unit's sandbox: an idle thread held 1.58 MB of memory with the default 8 MB stack
      (0.81 MB at 1 MB, 0.48 MB at 512 KB; Python raises RecursionError, it does not crash, on a small stack), and a
      thread that builds and drops a world kept 0.7 MB more in its own malloc arena (0.05 MB with two arenas): of the
      5.7 MB each hosted run cost (2,172 MB for 382 runs), 2.6 MB were thread stacks and 2.9 MB malloc arenas, so 476
      runs passed the 3,200 MB cap and the fleet ran an hourly cycle of handover and SIGKILL. The switch interval
      cut both ways in the sandbox (a planner's reads of read.db beside four busy threads: over 200 s at 5 ms, 22 s
      at 0.2 ms; reads of a small cached table beside eight: 13 s at 5 ms, 22 s at 0.2 ms): no default is changed.

USAGE:
  runhost.py              run forever (the service `runhost`)
  --fleet <dir>   the folder of the runners (default: this file's folder)
  --data <dir>    the unit's data folder (default /srv/collective/data)

Stdlib only. ASCII only.
"""

import argparse
import atexit                                     # noqa: F401  a run's `import atexit` gets its own face of it
import builtins
import fcntl
import itertools
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

EVERY = 1                    # seconds between two looks
ALIVE = 30                   # a state file older than this: the host is away
TAKE_BACK = 60               # a job that waited this long in the inbox is the dispatcher's again
MAX_RUNS = 600               # runs in flight at most
MAX_RSS_MB = 3200            # above this the host drains and starts fresh (500 ships + 8 GiB runner container)
MAX_RETIRING = 3             # retiring worker generations allowed in flight during drain-free handover
MAX_RETIRING_AGE = 900       # hard ceiling (15m) before a retiring worker is SIGTERM/SIGKILL'd
TOTAL_RSS_MB = 5800          # cap total RSS across active + retiring workers before pausing new handovers (8 GiB runner container)
DEBOUNCE = 5.0               # seconds watched files stay quiet before requesting a single handover
RETIRING_STOP_BEFORE = 450   # a retiring worker tells its runs to stop this long before MAX_RETIRING_AGE (at most half of it);
#                              180 s left 76 of 229 and 61 of 145 told runs on the worker at its kill (2026-12-02): a run
#                              hears the stop at its next sleep, and one inside a long engine goal sleeps minutes later
STACK_KB = 1024              # a run thread's stack (the system's 8 MB held 1.58 MB of memory per idle thread in gVisor)
SWITCH_MS = 0                # the interpreter's switch interval in ms; 0 keeps Python's own 5 ms (an experiment's knob only)
MEMORY_LEAVE_AFTER = 120     # a worker retired for its memory tells its runs to stop after this many seconds
ARENA_MAX = 2                # glibc malloc arenas (8 per core by default): a thread's dropped world stays in its own arena
SCRIPT = re.compile(r"^[a-z][a-z0-9_]*\.py$")
NUMBERS = itertools.count(1000001)   # what a run reads as its process id: its own, and above every real one (files named by os.getpid())
STOPPED = "stopped by the host's stop file"
ENDING = "stopped: the host is ending"
LEAVING = "stopped: the host is retiring"


def folder(data):
    """The host's folder in the unit's data folder."""
    return Path(data) / "fleet" / "host"


def job_file(pilot):
    """The file name of a pilot's job, by the fleet collector's rule for a ship's file."""
    return (re.sub(r"[^A-Za-z0-9_.-]", "_", pilot)[:60] or "pilot") + ".json"


def stamp(now=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now))


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, value):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(value), encoding="utf-8")
    os.replace(tmp, path)


# ---- the dispatcher's side ----

def accepting(data, now=None, kind=None):
    """True while a host is alive and takes runs: its state file is younger than ALIVE seconds and says so. With
    `kind`: also True while the live pool worker of that kind takes runs (the default worker may be full)."""
    state = read_json(folder(data) / "state.json", {})
    at = state.get("at") if isinstance(state, dict) else None
    now = time.time() if now is None else now
    if isinstance(at, (int, float)) and -ALIVE <= now - at <= ALIVE and state.get("accepting"):
        return True
    if kind:
        for pstate in pool_states(data, now).values():
            if pstate.get("accepting") and kind in (pstate.get("kinds") or []):
                return True
    return False


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _proc_rss_mb(pid):
    try:
        with open("/proc/%d/statm" % int(pid), encoding="ascii") as handle:
            return int(handle.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") // (1024 * 1024)
    except (OSError, ValueError, IndexError):
        return 0


def retiring_runs(data, pool=None):
    """Runs still flying in retiring worker generations during a drain-free handover (of one pool's generations
    when `pool` is given: '' the default worker's, a retiring file without a pool is the default worker's)."""
    home, total = folder(data), 0
    if not home.is_dir():
        return 0
    for path in sorted(home.glob("retiring.*.json")):
        info = read_json(path, {})
        if not isinstance(info, dict):
            continue
        if pool is not None and str(info.get("pool") or "") != pool:
            continue
        pid = info.get("pid")
        if _pid_alive(pid):
            total += int(info.get("runs") or 0)
    return total


def load(data):
    """Runs the host flies or is about to: active + retiring workers (every pool's too) and those waiting in inbox."""
    state = read_json(folder(data) / "state.json", {})
    pools = sum(int(st.get("runs") or 0) for st in pool_states(data).values())
    return int((state.get("runs") if isinstance(state, dict) else 0) or 0) + pools + retiring_runs(data) + waiting(data)


# ---- worker pools (game/runhost-policy.json; without pools the host is the one worker it always was) ----

POOL_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,23}$")
KIND = re.compile(r"^[a-z][a-z0-9_]*$")
POOL_FAILS = 3               # a pool worker that ended this often within POOL_FAIL_WINDOW rests POOL_REST seconds
POOL_FAIL_WINDOW = 300
POOL_REST = 600


def policy_path(fleet):
    """The pools' policy: FLEET_HOST_POLICY, else game/runhost-policy.json beside the fleet folder."""
    return Path(os.environ.get("FLEET_HOST_POLICY") or (Path(fleet).resolve().parent / "runhost-policy.json"))


def read_policy(path):
    """{"pools": [{name, kinds, max_runs, max_rss_mb, switch_ms}], "default": {max_runs, max_rss_mb, switch_ms}, "total_rss_mb": N or None,
    "errors": [...]} from the policy file. No file, an unreadable one or an empty "pools": no pool, the one worker of
    before. A pool with a bad name, no kind or a kind another pool already has is left out and named in errors."""
    out = {"pools": [], "default": {}, "total_rss_mb": None, "errors": []}
    raw = read_json(path, None)
    if raw is None:
        return out
    if not isinstance(raw, dict):
        out["errors"].append("the policy is no JSON object: no pool")
        return out

    def cap(value, what, errors):
        if value is None:
            return None
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
        errors.append("%s must be a whole number above 0" % what)
        return None

    def interval(value, errors):
        if value is None:
            return None
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0.05 <= value <= 20:
            return float(value)
        errors.append("switch_ms must be a number of milliseconds from 0.05 to 20")
        return None
    taken = {}
    for n, spec in enumerate(raw.get("pools") or []):
        name = spec.get("name") if isinstance(spec, dict) else None
        if not isinstance(name, str) or not POOL_NAME.match(name):
            out["errors"].append("pool %d: a name of 1-24 small letters, digits, '-' or '_' is needed: left out" % (n + 1))
            continue
        kinds = spec.get("kinds")
        if not isinstance(kinds, list) or not kinds or not all(isinstance(k, str) and KIND.match(k) for k in kinds):
            out["errors"].append("pool %s: `kinds` must be a list of route kinds (haul, hunt_net, ...): left out" % name)
            continue
        twice = sorted(k for k in kinds if k in taken)
        if twice or name in [p["name"] for p in out["pools"]]:
            out["errors"].append("pool %s: %s: left out" % (name, ("kind %s is pool %s's already" % (twice[0], taken[twice[0]])) if twice else "a second pool of that name"))
            continue
        errors = []
        entry = {"name": name, "kinds": sorted(set(kinds)), "max_runs": cap(spec.get("max_runs"), "max_runs", errors),
                 "max_rss_mb": cap(spec.get("max_rss_mb"), "max_rss_mb", errors), "switch_ms": interval(spec.get("switch_ms"), errors)}
        out["errors"] += ["pool %s: %s" % (name, e) for e in errors]
        out["pools"].append(entry)
        for k in entry["kinds"]:
            taken[k] = name
    default = raw.get("default") if isinstance(raw.get("default"), dict) else {}
    errors = []
    out["default"] = {"max_runs": cap(default.get("max_runs"), "max_runs", errors), "max_rss_mb": cap(default.get("max_rss_mb"), "max_rss_mb", errors),
                      "switch_ms": interval(default.get("switch_ms"), errors)}
    out["total_rss_mb"] = cap(raw.get("total_rss_mb"), "total_rss_mb", errors)
    out["errors"] += ["default: %s" % e for e in errors]
    return out


def job_kind(job):
    """The route kind of a job: the first word of its `what` (`haul haul-network`, `census <system>`)."""
    return str(job.get("what") or "").split(" ", 1)[0] if isinstance(job, dict) else ""


def pool_folder(data, name):
    return folder(data) / "pools" / name


def pool_states(data, now=None):
    """{pool: its state} of the pool workers alive now (a state file younger than ALIVE seconds); {} without pools."""
    base = folder(data) / "pools"
    if not base.is_dir():
        return {}
    now = time.time() if now is None else now
    out = {}
    for path in sorted(base.glob("*/state.json")):
        state = read_json(path, None)
        at = state.get("at") if isinstance(state, dict) else None
        if isinstance(at, (int, float)) and -ALIVE <= now - at <= ALIVE:
            out[path.parent.name] = state
    return out


def waiting(data):
    """How many runs wait in the host's inbox."""
    inbox = folder(data) / "inbox"
    return len(list(inbox.glob("*.json"))) if inbox.is_dir() else 0


def submit(data, pilot, what, script, argv, env=None, now=None):
    """Hand one run to the host: a job file in its inbox, written whole (the host never reads half a file). The
    pilot's order file, naming `what`, is written first by the caller."""
    home = folder(data)
    (home / "inbox").mkdir(parents=True, exist_ok=True)
    job = {"pilot": pilot, "what": what, "script": script, "argv": [str(a) for a in argv], "env": dict(env or {}), "at": stamp(now)}
    tmp = home / (job_file(pilot) + ".tmp")
    tmp.write_text(json.dumps(job), encoding="utf-8")
    os.replace(tmp, home / "inbox" / job_file(pilot))


def take_back(data, now=None, after=TAKE_BACK):
    """[job] the host did not take within `after` seconds, each taken out of its inbox: the caller starts them itself.
    A job is taken by a rename, as the host takes it: whoever is first has it, never both."""
    home, out = folder(data), []
    now = time.time() if now is None else now
    for path in sorted((home / "inbox").glob("*.json")) if (home / "inbox").is_dir() else []:
        mine = home / ("back." + path.name)
        try:
            if now - path.stat().st_mtime < after:
                continue
            os.rename(path, mine)
        except OSError:
            continue
        job = read_json(mine, None)
        try:
            mine.unlink()
        except OSError:
            pass
        if isinstance(job, dict) and job.get("pilot") and job.get("script"):
            out.append(job)
    return out


# ---- the host ----

class Facade:
    """A module as one run sees it: its own value where a process of its own would have one, the real module for the rest."""

    def __init__(self, real, **own):
        object.__setattr__(self, "_real", real)
        for name, value in own.items():
            object.__setattr__(self, name, value)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_real"), name)


def guarded(stream, call, *args, **options):
    """Call something of a run's on its way out; what it raises is reported in the run's log and ends nothing else."""
    try:
        call(*args, **options)
    except SystemExit:
        pass
    except BaseException:
        traceback.print_exc(file=stream)


def run_in_thread(script_path, argv, pilot, what, env_extra=None, on_line=None, caller_stdout=None, caller_sleep=None):
    """Execute another fleet runner script inside the caller's thread (0 MB extra OS process overhead).
    Captures stdout/stderr line-by-line via a tee stream so callers (`mine_net.py`, `hunt_net.py`) can
    inspect output lines in flight without spawning a 65 MB child Python process."""
    target_out = caller_stdout if caller_stdout is not None else sys.stdout

    class _LineTee:
        def __init__(self, target, cb):
            self._t, self._cb, self._buf = target, cb, ""
        def write(self, s):
            if not s:
                return 0
            try:
                self._t.write(s)
            except Exception:
                pass
            if self._cb:
                self._buf += s
                while "\n" in self._buf:
                    line, self._buf = self._buf.split("\n", 1)
                    try:
                        self._cb(line + "\n")
                    except Exception:
                        pass
            return len(s)
        def flush(self):
            try:
                self._t.flush()
            except Exception:
                pass
            if self._cb and self._buf:
                rem, self._buf = self._buf, ""
                try:
                    self._cb(rem)
                except Exception:
                    pass

    sp = Path(script_path)
    code = compile(sp.read_text(encoding="utf-8"), str(sp), "exec")
    stream = _LineTee(target_out, on_line)
    env = {k: v for k, v in os.environ.items() if k.startswith("FLEET_")}
    if env_extra:
        env.update({str(k): str(v) for k, v in env_extra.items() if str(k).startswith("FLEET_")})
    job = {"pilot": str(pilot), "what": str(what), "script": sp.name, "argv": [str(a) for a in argv], "env": env}
    stop = Stop()
    scope, mods, leaving = world(sp, job, stream, stop)
    if caller_sleep is not None:
        mods["time"] = Facade(time, sleep=caller_sleep)
    rc = 0
    try:
        exec(code, scope)
    except SystemExit as leave:
        if isinstance(leave.code, int):
            rc = leave.code
        elif leave.code is not None:
            stream.write(str(leave.code) + "\n")
            rc = 1
    except BaseException as error:
        guarded(stream, mods["sys"].excepthook, type(error), error, error.__traceback__)
        rc = 1
    finally:
        for call, args, options in reversed(leaving):
            guarded(stream, call, *args, **options)
        del leaving[:]
        scope.clear()
        stream.flush()
    return rc


def world(script, job, stream, stop):
    """(the globals the runner's script is run in, its modules, its exit list). A runner is written as a program of
    its own: it reads `sys.argv`, prints, registers with `atexit`, sets `sys.excepthook`, names files by `os.getpid()`,
    puts its folder into `sys.path`. In a thread each of these would be every run's at once, so the script's
    `import sys` (os, time, atexit, signal) gets a module of this run's own. `time.sleep` is where a run is told to
    stop: once, with the SystemExit a runner's own signal handler raises; its sleeps after that are plain sleeps."""
    leaving, told = [], []

    def report(kind, error, trace):
        traceback.print_exception(kind, error, trace, file=stream)

    def register(call, *args, **options):
        leaving.append((call, args, options))
        return call

    def unregister(call):
        leaving[:] = [entry for entry in leaving if entry[0] != call]

    def leave(code=0):
        raise SystemExit(code)

    def nap(seconds):
        if told:
            time.sleep(seconds)
        elif stop.wait(max(float(seconds), 0)):
            told.append(True)
            raise SystemExit(stop.why)

    env = dict(os.environ)
    env.update({str(key): str(value) for key, value in (job.get("env") or {}).items() if str(key).startswith("FLEET_")})
    number = next(NUMBERS)
    mods = {"sys": Facade(sys, argv=[str(script)] + [str(a) for a in job.get("argv") or []], stdout=stream, stderr=stream, excepthook=report,
                          __excepthook__=report, path=list(sys.path)),
            "atexit": Facade(sys.modules["atexit"], register=register, unregister=unregister),
            "signal": Facade(signal, signal=lambda number, handler: signal.SIG_DFL),
            "time": Facade(time, sleep=nap),
            "os": Facade(os, _exit=leave, environ=env, getenv=lambda key, default=None: env.get(key, default), getpid=lambda: number)}

    def importer(module, globals=None, locals=None, fromlist=(), level=0):
        found = builtins.__import__(module, globals, locals, fromlist, level)
        top = module.partition(".")[0]
        return mods[top] if level == 0 and top in mods and (module == top or not fromlist) else found

    def say(*values, **options):
        options.setdefault("file", stream)
        print(*values, **options)

    scope = {"__name__": "__main__", "__file__": str(script), "__builtins__": dict(vars(builtins), __import__=importer, print=say)}
    return scope, mods, leaving


class Stop(threading.Event):
    why = STOPPED


def tune_worker(env=None):
    """Settings of a worker process for hundreds of run threads, made before its first run; returns what was set.
    Thread stacks of FLEET_HOST_STACK_KB (default STACK_KB, at least 256), the switch interval FLEET_HOST_SWITCH_MS
    (default SWITCH_MS: none set) and glibc's M_ARENA_MAX FLEET_HOST_ARENA_MAX (default ARENA_MAX, by mallopt: no
    restart of the parent needed); 0 keeps the system's own. A platform without one of them keeps its own."""
    env = os.environ if env is None else env
    done = {}
    try:
        kb = int(float(env.get("FLEET_HOST_STACK_KB") or STACK_KB))
        if kb > 0:
            threading.stack_size(max(256, kb) * 1024)
            done["stack_kb"] = max(256, kb)
    except (ValueError, RuntimeError):
        pass
    try:
        ms = float(env.get("FLEET_HOST_SWITCH_MS") or SWITCH_MS)
        if ms > 0:
            sys.setswitchinterval(ms / 1000.0)
            done["switch_ms"] = ms
    except ValueError:
        pass
    try:
        arenas = int(float(env.get("FLEET_HOST_ARENA_MAX") or ARENA_MAX))
        if arenas > 0:
            import ctypes
            if ctypes.CDLL(None).mallopt(-8, arenas) == 1:          # M_ARENA_MAX
                done["arena_max"] = arenas
    except (ImportError, OSError, AttributeError, ValueError):
        pass
    return done


def rss_mb():
    """Megabytes this program holds in memory now; 0 when it cannot be read."""
    try:
        with open("/proc/self/statm", encoding="ascii") as handle:
            return int(handle.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") // (1024 * 1024)
    except (OSError, ValueError, IndexError):
        try:
            import resource
            return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
        except (ImportError, OSError, ValueError):
            return 0


class Host:
    def __init__(self, fleet, data, say=print, max_runs=MAX_RUNS, max_rss_mb=MAX_RSS_MB, managed=False, debounce=None, pool="", kinds=None):
        self.fleet, self.data, self.say = Path(os.path.realpath(fleet)), data, say
        self.max_runs, self.max_rss_mb = max_runs, max_rss_mb
        self.managed = bool(managed)
        if debounce is None:
            self.debounce = float(os.environ.get("FLEET_HOST_DEBOUNCE") or DEBOUNCE) if self.managed else 0.0
        else:
            self.debounce = max(0.0, float(debounce))
        self.folder = folder(data)
        for part in ("inbox", "running", "stop"):
            (self.folder / part).mkdir(parents=True, exist_ok=True)
        # A pool worker takes the jobs of its kinds only and keeps its state, handover request and drain file in
        # host/pools/<pool>/; inbox, running and stop stay shared. The default worker ('') takes every other job,
        # and a pool's kinds too while that pool has no live state file (down, resting, or not configured).
        self.pool, self.kinds = str(pool or ""), (frozenset(kinds) if kinds else frozenset())
        self.home = pool_folder(data, self.pool) if self.pool else self.folder
        if self.pool:
            self.home.mkdir(parents=True, exist_ok=True)
        (Path(data) / "routes" / "logs").mkdir(parents=True, exist_ok=True)
        if str(self.fleet) not in sys.path:
            sys.path.insert(0, str(self.fleet))          # a runner's `import division` finds it; a run's own sys.path is a copy
        self.runs = {}                   # job file name -> (thread, its stop event, the job)
        self.codes = {}                  # script -> (what its file looked like, its compiled text)
        self.seen = {}                   # watched file -> what it looked like when first seen
        self.pending_change = ("", 0.0)  # (filename, last_changed_epoch) waiting for debounce quiet window
        self.draining = ""               # why the host takes no new run and ends when the last one has ended
        self.retired = False             # managed worker handed over inbox/state to replacement; finishes in-flight runs only
        self.retire_requested = ""       # external retire request from parent (SIGUSR2 after replacement confirmed)
        self.handover_requested = ""     # handover queued with parent; worker keeps accepting until SIGUSR2 arrives
        self.wrote = (None, None, 0.0)   # the state last written: accepting, runs, when
        self.retire_wrote = (None, 0.0)  # retiring marker last written: runs, when
        self.flown = 0
        self.tuned = {}                  # what tune_worker set in this process (written into the state file)
        self.retired_at = 0.0            # when this generation began to retire
        self.told_to_leave = False       # its runs were told to stop before the hard limit
        max_age = float(os.environ.get("FLEET_HOST_MAX_RETIRING_AGE") or MAX_RETIRING_AGE)
        self.leave_after = (max_age - min(RETIRING_STOP_BEFORE, max_age / 2.0)) if self.managed and max_age > 0 else 0.0

    def request_retire(self, reason="parent handover"):
        if not self.retire_requested:
            self.retire_requested = reason

    def _running_elsewhere(self, run_path):
        info = read_json(run_path, None)
        if not isinstance(info, dict):
            return False
        pid = info.get("pid")
        return bool(isinstance(pid, int) and pid != os.getpid() and _pid_alive(pid))

    # -- what the host looks at --

    def order_names(self, job):
        """True when the pilot's order file names the job's work."""
        order = read_json(Path(self.data) / "fleet" / "orders" / (str(job.get("pilot")) + ".json"), {})
        return isinstance(order, dict) and bool(job.get("what")) and order.get("what") == job.get("what")

    def changed(self, now=None):
        """The name of a watched file that changed on disk once quiet for `self.debounce` seconds, or ''."""
        ts = time.time() if now is None else float(now)
        watched = {os.path.realpath(__file__)}
        prefix = str(self.fleet) + os.sep
        _non_runner = frozenset((
            "kpi_engine.py", "network_ctrl.py", "accounting.py", "collective_mcp.py",
            "station_pnl.py", "watchdog.py", "scorecard.py", "hive.py",
        ))
        for module in list(sys.modules.values()):
            path = getattr(module, "__file__", None)
            if isinstance(path, str) and path.startswith(prefix) and os.sep not in path[len(prefix):]:
                if os.path.basename(path) not in _non_runner:
                    watched.add(path)
        changed_name = ""
        for path in sorted(watched):
            try:
                found = os.stat(path)
                sig = (found.st_mtime_ns, found.st_size)
            except OSError:
                sig = None
            prev = self.seen.setdefault(path, sig)
            if prev != sig:
                self.seen[path] = sig
                if not changed_name:
                    changed_name = os.path.basename(path)
        if changed_name:
            if self.debounce <= 0.0:
                self.pending_change = ("", 0.0)
                return changed_name
            self.pending_change = (changed_name, ts)
            return ""
        if self.pending_change[0] and (ts - self.pending_change[1]) >= self.debounce:
            ready = self.pending_change[0]
            self.pending_change = ("", 0.0)
            return ready
        return ""

    def code(self, script):
        """The runner's script compiled, read again when its file changed."""
        path = self.fleet / script
        found = path.stat()
        looked = (found.st_mtime_ns, found.st_size)
        if self.codes.get(script, (None, None))[0] != looked:
            self.codes[script] = (looked, compile(path.read_text(encoding="utf-8"), str(path), "exec"))
        return self.codes[script][1]

    # -- one look --

    def recover(self, skip_live=False):
        """Free the pilots of the runs a dead host left in `running/`; returns one line per run. A job a dead worker had
        claimed (taking.<pid>.<job>) but not started goes back to the inbox (the dispatcher's take_back sees it)."""
        lines = []
        for path in sorted(self.folder.glob("taking.*.json")):
            parts = path.name.split(".", 2)
            pid = int(parts[1]) if len(parts) == 3 and parts[1].isdigit() else None
            if pid is not None and pid != os.getpid() and _pid_alive(pid):
                continue
            try:
                os.rename(path, self.folder / "inbox" / parts[2])
            except (OSError, IndexError):
                pass
        for path in sorted((self.folder / "running").glob("*.json")):
            job = read_json(path, {})
            if skip_live and isinstance(job, dict):
                pid = job.get("pid")
                if isinstance(pid, int) and pid != os.getpid() and _pid_alive(pid):
                    continue
            pilot = str(job.get("pilot") or path.stem) if isinstance(job, dict) else path.stem
            freed = False
            if isinstance(job, dict) and self.order_names(job):
                try:
                    (Path(self.data) / "fleet" / "orders" / (pilot + ".json")).unlink()
                    freed = True
                except OSError:
                    pass
            lines.append("%s: its run `%s` died with the host before this one%s" % (
                pilot, job.get("what") if isinstance(job, dict) else "?", ": the pilot is free again" if freed else "; its order file is another's or gone"))
            try:
                path.unlink()
            except OSError:
                pass
        return lines

    def refuse(self, job, path, why):
        self.say("%s: `%s` not flown: %s" % (job.get("pilot") if isinstance(job, dict) else path.stem, job.get("what") if isinstance(job, dict) else "?", why))
        try:
            path.unlink()
        except OSError:
            pass

    def take(self, path):
        """One job of the inbox: flown, or refused and removed. The job is first claimed by a rename (as the
        dispatcher's take_back takes one): of two workers, or a worker and take_back, whoever renames first has it."""
        name = path.name
        claimed = self.folder / ("taking.%d.%s" % (os.getpid(), name))
        try:
            os.rename(path, claimed)
        except OSError:
            return None                                  # another worker, or the dispatcher, took it first
        path = claimed
        job = read_json(path, None)
        if not isinstance(job, dict):
            return self.refuse({}, path, "the job file is no JSON object")
        pilot, script = str(job.get("pilot") or ""), str(job.get("script") or "")
        if not pilot or "/" in pilot or pilot in (".", "..") or job_file(pilot) != name:
            return self.refuse(job, path, "the job names no pilot of its file")
        if not SCRIPT.match(script) or not (self.fleet / script).is_file():
            return self.refuse(job, path, "`%s` is no script of the fleet folder" % script)
        run_marker = self.folder / "running" / name
        if name in self.runs:
            self.runs[name][1].set()                     # that run kept its order file stale for the dispatcher to give new work: it is stuck
            return self.refuse(job, path, "the pilot's last run has not ended; it is told to stop")
        if run_marker.exists() and self._running_elsewhere(run_marker):
            try:
                (self.folder / "stop" / pilot).write_text("", encoding="ascii")
            except OSError:
                pass
            return self.refuse(job, path, "the pilot's last run has not ended in another worker; it is told to stop")
        if not self.order_names(job):
            return self.refuse(job, path, "the pilot's order file does not name this work")
        try:
            code = self.code(script)
        except (OSError, SyntaxError, ValueError) as error:
            return self.refuse(job, path, "%s does not compile: %s" % (script, " ".join(str(error).split())[:120]))
        job["since"] = stamp()
        job["pid"] = os.getpid()
        if self.pool:
            job["pool"] = self.pool
        try:
            write_json(self.folder / "running" / name, job)
            path.unlink()
        except OSError as error:
            return self.refuse(job, path, "the job could not be moved: %s" % error)
        stop = Stop()
        thread = threading.Thread(target=self.fly, args=(job, name, code, stop), name="run " + pilot, daemon=True)
        self.runs[name] = (thread, stop, job)
        self.flown += 1
        thread.start()

    def wants(self, path, pooled):
        """True when this worker takes the job of `path`: a pool worker the jobs of its kinds; the default worker every
        job but those of a kind whose pool worker is alive and accepting (`pooled`: those kinds now)."""
        if not self.pool and not pooled:
            return True                                  # no pool: the one worker of before takes every job
        kind = job_kind(read_json(path, None))
        return (kind in self.kinds) if self.pool else (kind not in pooled)

    def pooled_kinds(self, now):
        """The kinds the live, accepting pool workers take now (the default worker leaves those jobs to them)."""
        out = set()
        for name, state in pool_states(self.data, now).items():
            if name != self.pool and state.get("accepting") and isinstance(state.get("kinds"), list):
                out.update(str(k) for k in state["kinds"])
        return out

    def _retire_path(self):
        return self.folder / ("retiring.%d.json" % os.getpid())

    def _write_retiring(self, now):
        if len(self.runs) == self.retire_wrote[0] and 0 <= now - self.retire_wrote[1] < 5:
            return
        try:
            write_json(self._retire_path(), {"pid": os.getpid(), "runs": len(self.runs), "memory_mb": rss_mb(), "pool": self.pool,
                                             "reason": self.draining, "at": now, "updated_at": stamp(now)})
            self.retire_wrote = (len(self.runs), now)
        except OSError:
            pass

    def step(self, now=None):
        """One look. False when the host has drained and must end, so that the shelf starts it fresh."""
        now = time.time() if now is None else now
        finished = [n for n, run in self.runs.items() if not run[0].is_alive()]
        for name in finished:
            del self.runs[name]
        if finished:
            try:
                wake = Path(self.data) / "fleet" / "dispatch_wake"
                wake.parent.mkdir(parents=True, exist_ok=True)
                wake.write_text(str(now), encoding="ascii")
            except OSError:
                pass
        for path in sorted((self.folder / "stop").iterdir()):
            jname = job_file(path.name)
            run = self.runs.get(jname)
            if run:
                run[1].set()
                self.say("%s: its run `%s` is told to stop (stop file)" % (path.name, run[2].get("what")))
                try:
                    path.unlink()
                except OSError:
                    pass
            elif not self.retired:
                # Leave stop files belonging to a live retiring worker untouched so that worker handles them.
                rm = self.folder / "running" / jname
                owned_elsewhere = rm.exists() and self._running_elsewhere(rm)
                try:
                    stale_stop = (now - path.stat().st_mtime) > 15
                except OSError:
                    stale_stop = False
                if not owned_elsewhere or stale_stop:
                    try:
                        path.unlink()
                    except OSError:
                        pass
        if not self.draining:
            if self.retire_requested:
                self.draining = self.handover_requested or self.retire_requested
                self.handover_requested = ""
                if self.managed:
                    self.retired = True
                    self.retired_at = now
                    if self.draining.startswith("memory above") and self.leave_after:
                        self.leave_after = min(self.leave_after, float(MEMORY_LEAVE_AFTER))
                    if self.pool and read_json(self.home / "state.json", {}).get("pid") == os.getpid():
                        try:
                            (self.home / "state.json").unlink()      # a pool that leaves: the default takes its kinds at once
                        except OSError:
                            pass
                    self.say("retiring for drain-free handover (%s): %d run(s) finish cleanly while replacement accepts" % (self.draining, len(self.runs)))
                else:
                    self.say("draining (%s): %d run(s) in flight end first, no new run is taken" % (self.draining, len(self.runs)))
            else:
                want = ""
                found = self.changed(now)
                if found:
                    want = "%s changed on disk" % found
                elif (self.home / "drain").exists():
                    want = "the drain file"
                elif self.max_rss_mb and rss_mb() > self.max_rss_mb:
                    want = "memory above %d MB" % self.max_rss_mb
                if want:
                    if self.managed:
                        if not self.handover_requested or not (self.home / "handover.json").exists():
                            self.handover_requested = want
                            try:
                                write_json(self.home / "handover.json", {"pid": os.getpid(), "reason": want, "at": now})
                            except OSError:
                                pass
                            self.say("requesting drain-free handover (%s): continuing to accept until replacement is confirmed" % want)
                    else:
                        self.draining = want
                        self.say("draining (%s): %d run(s) in flight end first, no new run is taken" % (self.draining, len(self.runs)))
        if self.draining and not self.runs:
            if self.retired:
                try:
                    self._retire_path().unlink()
                except OSError:
                    pass
                self.say("retired worker ended cleanly: %s" % self.draining)
                return False
            try:
                (self.home / "drain").unlink()
            except OSError:
                pass
            self.write_state(now, False)
            self.say("ending for a fresh start: %s" % self.draining)
            return False
        if self.retired:
            if self.leave_after and not self.told_to_leave and now - self.retired_at >= self.leave_after:
                # the parent ends this generation at MAX_RETIRING_AGE (SIGTERM, then SIGKILL: 2026-12-02 03:40 UTC it
                # killed 476 runs that way); told now, each run ends at its next sleep as a run ends: row, order, log
                self.told_to_leave = True
                for _thread, stop, _job in self.runs.values():
                    stop.why = LEAVING
                    stop.set()
                self.say("retiring for %.0f s: %d run(s) told to stop before the hard limit" % (now - self.retired_at, len(self.runs)))
            self._write_retiring(now)
            return True
        if not self.draining:
            used_other = retiring_runs(self.data, self.pool) if self.managed else 0
            pooled = self.pooled_kinds(now) if not self.pool else set()
            for path in sorted((self.folder / "inbox").glob("*.json")):
                if len(self.runs) + used_other >= self.max_runs:
                    break
                if self.wants(path, pooled):
                    self.take(path)
        used_other = retiring_runs(self.data, self.pool) if self.managed else 0
        self.write_state(now, not self.draining and (len(self.runs) + used_other) < self.max_runs)
        return True

    def write_state(self, now, accepting_now):
        if (accepting_now, len(self.runs)) == self.wrote[:2] and 0 <= now - self.wrote[2] < 5:
            return
        state = {"updated_at": stamp(now), "at": now, "accepting": accepting_now, "runs": len(self.runs),
                 "flown": self.flown, "draining": self.draining, "memory_mb": rss_mb(), "pid": os.getpid(),
                 "threads": threading.active_count()}
        if self.tuned:
            state["tuned"] = dict(self.tuned)
        if self.pool:
            state.update(pool=self.pool, kinds=sorted(self.kinds), max_runs=self.max_runs, max_rss_mb=self.max_rss_mb)
        cache = sys.modules.get("worldcache")
        if cache is not None and hasattr(cache, "stats"):
            try:
                state["cache"] = cache.stats(8)          # {world: [loads, seconds loading, stale served]} since start
            except Exception:
                pass
        try:
            write_json(self.home / "state.json", state)
            self.wrote = (accepting_now, len(self.runs), now)
        except OSError:
            pass

    def close(self, grace=8.0):
        """The host is ending now: every run is told to stop and given `grace` seconds to leave as a run leaves."""
        for _thread, stop, _job in self.runs.values():
            stop.why = ENDING
            stop.set()
        limit = time.time() + grace
        while time.time() < limit and any(run[0].is_alive() for run in self.runs.values()):
            time.sleep(0.05)
        left = sorted(str(run[2].get("pilot")) for run in self.runs.values() if run[0].is_alive())
        if self.retired:
            try:
                self._retire_path().unlink()
            except OSError:
                pass
        else:
            self.write_state(time.time() + 6, False)
        return left

    # -- one run --

    def fly(self, job, name, code, stop):
        """One run, start to end, in its own thread: the runner's script with this run's arguments and log, ended the
        way Python ends a process: an exception goes to the run's `sys.excepthook`, a `sys.exit` with a text prints
        it, then what the run gave `atexit` is called, the last registered first."""
        try:
            with open(Path(self.data) / "routes" / "logs" / (str(job["pilot"]) + ".log"), "w", encoding="utf-8", buffering=1) as stream:
                scope, mods, leaving = world(self.fleet / job["script"], job, stream, stop)
                try:
                    exec(code, scope)
                except SystemExit as leave:
                    if leave.code is not None and not isinstance(leave.code, int):
                        print(leave.code, file=stream)
                except BaseException as error:
                    guarded(stream, mods["sys"].excepthook, type(error), error, error.__traceback__)
                for call, args, options in reversed(leaving):
                    guarded(stream, call, *args, **options)
                del leaving[:]
                scope.clear()                            # the run's functions hold its globals and they hold the functions: let go now
        except BaseException as error:                   # the host's own fault must not leave the run listed as flying
            self.say("%s: its run ended on the host's fault: %s: %s" % (job.get("pilot"), type(error).__name__, " ".join(str(error).split())[:160]))
        finally:
            try:
                rm = self.folder / "running" / name
                info = read_json(rm, {})
                if not isinstance(info, dict) or info.get("pid") in (None, os.getpid()):
                    rm.unlink()
            except OSError:
                pass
            try:
                op = Path(self.data) / "fleet" / "orders" / (str(job.get("pilot") or "") + ".json")
                if op.exists():
                    cur_o = read_json(op, {})
                    if isinstance(cur_o, dict) and cur_o.get("what") == job.get("what"):
                        op.unlink()
            except OSError:
                pass
            try:
                wake = Path(self.data) / "fleet" / "dispatch_wake"
                wake.parent.mkdir(parents=True, exist_ok=True)
                wake.write_text(str(time.time()), encoding="ascii")
            except OSError:
                pass


def _run_worker(args, say):
    tuned = tune_worker()                         # before the first run thread exists
    pool = str(getattr(args, "pool", "") or "")
    kinds = [k for k in str(getattr(args, "kinds", "") or "").split(",") if k]
    host = Host(args.fleet, args.data, say=say, max_runs=int(os.environ.get("FLEET_HOST_MAX_RUNS") or MAX_RUNS),
                max_rss_mb=int(os.environ.get("FLEET_HOST_MAX_MB") or MAX_RSS_MB), managed=True, pool=pool, kinds=kinds)
    host.tuned = tuned
    if pool:
        say("pool %s: worker %d takes %s" % (pool, os.getpid(), ", ".join(sorted(kinds))))
    for line in host.recover(skip_live=True):
        say(line)
    leaving = []
    signal.signal(signal.SIGTERM, lambda number, frame: leaving.append(number))
    if hasattr(signal, "SIGUSR2"):
        signal.signal(signal.SIGUSR2, lambda number, frame: host.request_retire("parent handover"))
    try:
        import faulthandler
        faulthandler.register(signal.SIGUSR1, file=sys.stderr, all_threads=True)
    except (ImportError, AttributeError, ValueError, OSError):
        pass
    say("worker %d started: at most %d runs, %d MB" % (os.getpid(), host.max_runs, host.max_rss_mb))
    while host.step():
        if leaving:
            left = host.close()
            say("worker %d stopped by a signal: %d run(s) were told to stop%s" % (
                os.getpid(), len(host.runs), ("; not out in time: " + ", ".join(left)) if left else ""))
            return 0
        time.sleep(float(os.environ.get("FLEET_HOST_EVERY") or EVERY))
    return 0


def _file_sig(path):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def worker_command(args, spec=None):
    """(argv, env) of one worker process: the default worker's is the command of before, word for word; a pool's adds
    --pool and --kinds, and its caps (or the default's caps from the policy) ride in FLEET_HOST_MAX_RUNS / _MAX_MB."""
    script = os.path.realpath(__file__)
    cmd = [sys.executable, "-I", "-B", script, "--worker", "--fleet", args.fleet, "--data", args.data]
    env = dict(os.environ)
    spec = spec or {}
    if spec.get("name"):
        cmd += ["--pool", spec["name"], "--kinds", ",".join(spec["kinds"])]
    if spec.get("max_runs"):
        env["FLEET_HOST_MAX_RUNS"] = str(spec["max_runs"])
    if spec.get("max_rss_mb"):
        env["FLEET_HOST_MAX_MB"] = str(spec["max_rss_mb"])
    if spec.get("switch_ms"):
        env["FLEET_HOST_SWITCH_MS"] = str(spec["switch_ms"])     # an experiment per pool: the interpreter's switch interval
    return cmd, env


def wanted_slots(policy):
    """{slot: spec} the parent keeps running: '' the default worker (with the policy's default caps), then each pool."""
    out = {"": dict(policy.get("default") or {}, name="")}
    for spec in policy.get("pools") or []:
        out[spec["name"]] = dict(spec)
    return out


def _run_parent(args, say):
    home = folder(args.data)
    for part in ("inbox", "running", "stop"):
        (home / part).mkdir(parents=True, exist_ok=True)
    lock = open(home / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("another host flies the runs: this one ends")
    stale_files = list(home.glob("retiring.*.json")) + [home / "handover.json"]
    stale_files += list(home.glob("pools/*/state.json")) + list(home.glob("pools/*/handover.json"))
    for stale in stale_files:
        try:
            stale.unlink()
        except OSError:
            pass
    for line in Host(args.fleet, args.data, say=say).recover(skip_live=True):
        say(line)
    leaving = []
    signal.signal(signal.SIGTERM, lambda number, frame: leaving.append(number))
    script = os.path.realpath(__file__)
    script_sig = _file_sig(script)
    script_changed_at = 0.0
    debounce = max(0.0, float(os.environ.get("FLEET_HOST_DEBOUNCE") or DEBOUNCE))
    max_retiring = int(os.environ.get("FLEET_HOST_MAX_RETIRING") or MAX_RETIRING)
    max_retiring_age = float(os.environ.get("FLEET_HOST_MAX_RETIRING_AGE") or MAX_RETIRING_AGE)
    retiring_grace = float(os.environ.get("FLEET_HOST_RETIRING_GRACE") or 15.0)
    ppath = policy_path(args.fleet)
    policy_sig, policy_changed_at = _file_sig(ppath), 0.0
    policy = read_policy(ppath)
    for line in policy["errors"]:
        say("runhost policy %s: %s" % (ppath.name, line))

    def total_cap():
        return int(os.environ.get("FLEET_HOST_TOTAL_MB") or policy.get("total_rss_mb") or TOTAL_RSS_MB)

    def slot_home(name):
        return pool_folder(args.data, name) if name else home

    def label(name):
        return ("pool %s: " % name) if name else ""

    def spawn(name, spec):
        cmd, env = worker_command(args, spec)
        if name:
            slot_home(name).mkdir(parents=True, exist_ok=True)
        return subprocess.Popen(cmd, env=env)

    def forget_pool_state(name):
        """A pool that stops taking runs drops its state at once: the default worker takes its kinds from now on."""
        if name:
            for f in (slot_home(name) / "state.json", slot_home(name) / "handover.json"):
                try:
                    f.unlink()
                except OSError:
                    pass

    slots = {}               # slot -> {"spec", "proc", "respawn_at", "fails": [epochs], "rest_until"}
    for name, spec in wanted_slots(policy).items():
        slots[name] = {"spec": spec, "proc": spawn(name, spec), "respawn_at": 0.0, "fails": [], "rest_until": 0.0}
    retiring = []
    pending = {}             # slot -> why it is to hand over as soon as the caps allow (a drain or a change of runhost.py)
    drain_done = None        # the host drain file's signature already passed on to the pools
    if len(slots) == 1:
        say("host supervisor started (drain-free handover enabled, active worker pid %d)" % slots[""]["proc"].pid)
    else:
        say("host supervisor started (drain-free handover enabled, %d workers: %s)" % (len(slots), ", ".join(
            "%s pid %d" % (n or "default", s["proc"].pid) for n, s in sorted(slots.items()))))

    def handover(name, reason):
        slot = slots[name]
        total_rss = sum(_proc_rss_mb(s["proc"].pid) for s in slots.values() if s["proc"] is not None) + \
            sum(_proc_rss_mb(e["proc"].pid) for e in retiring)
        own_retiring = sum(1 for e in retiring if e["pool"] == name)
        cap = total_cap()
        if own_retiring >= max_retiring or (cap and total_rss >= cap):
            return False
        for f in (slot_home(name) / "handover.json", slot_home(name) / "drain"):
            try:
                f.unlink()
            except OSError:
                pass
        old = slot["proc"]
        if hasattr(signal, "SIGUSR2"):
            try:
                old.send_signal(signal.SIGUSR2)
            except OSError:
                pass
        retiring.append({"proc": old, "retired_at": time.time(), "term_at": 0.0, "pool": name})
        slot["proc"] = spawn(name, slot["spec"])
        say("%sdrain-free handover (%s): worker %d retiring (%d retiring total), new worker %d accepting immediately" % (
            label(name), reason, old.pid, len(retiring), slot["proc"].pid))
        return True

    try:
        while not leaving:
            now_ts = time.time()
            still = []
            for entry in retiring:
                proc = entry["proc"]
                if proc.poll() is not None:
                    try:
                        (home / ("retiring.%d.json" % proc.pid)).unlink()
                    except OSError:
                        pass
                    # A retiring worker past its limit gets SIGTERM, gives its runs 8 s (Host.close) and ends by itself
                    # with the deaf ones still on it: their markers and order files stayed, and until 2026-12-02 only the
                    # SIGKILL branch below and a worker's start freed them (the ships stood 11 to 20 minutes, until the
                    # order's age let the dispatcher in). Runs of live workers are skipped.
                    for _rline in Host(args.fleet, args.data, say=say).recover(skip_live=True):
                        say(_rline)
                    continue
                if max_retiring_age > 0 and (now_ts - entry["retired_at"]) >= max_retiring_age:
                    if not entry["term_at"]:
                        try:
                            proc.terminate()
                        except OSError:
                            pass
                        entry["term_at"] = now_ts
                        say("retiring worker %d exceeded %.0fs hard TTL -- sending SIGTERM" % (proc.pid, max_retiring_age))
                        still.append(entry)
                    elif (now_ts - entry["term_at"]) >= retiring_grace:
                        try:
                            proc.kill()
                        except OSError:
                            pass
                        try:
                            proc.wait(timeout=5)
                        except Exception:
                            pass
                        try:
                            (home / ("retiring.%d.json" % proc.pid)).unlink()
                        except OSError:
                            pass
                        say("retiring worker %d ignored SIGTERM -- sent SIGKILL and unlinked retiring file" % proc.pid)
                        for _rline in Host(args.fleet, args.data, say=say).recover(skip_live=True):
                            say(_rline)
                    else:
                        still.append(entry)
                else:
                    still.append(entry)
            retiring = still

            # the policy: read again once it has been quiet for the debounce; pools come, go or change in place
            now_psig = _file_sig(ppath)
            if now_psig != policy_sig:
                policy_sig, policy_changed_at = now_psig, now_ts
            if policy_changed_at and now_ts - policy_changed_at >= debounce:
                policy_changed_at = 0.0
                policy = read_policy(ppath)
                for line in policy["errors"]:
                    say("runhost policy %s: %s" % (ppath.name, line))
                want = wanted_slots(policy)
                for name in sorted(set(slots) - set(want)):
                    slot = slots.pop(name)
                    pending.pop(name, None)
                    forget_pool_state(name)
                    if slot["proc"] is not None and slot["proc"].poll() is None:
                        if hasattr(signal, "SIGUSR2"):
                            try:
                                slot["proc"].send_signal(signal.SIGUSR2)
                            except OSError:
                                pass
                        retiring.append({"proc": slot["proc"], "retired_at": now_ts, "term_at": 0.0, "pool": name})
                    say("%sleft the policy: its worker retires, the default worker takes its kinds" % label(name))
                for name, spec in sorted(want.items()):
                    if name not in slots:
                        slots[name] = {"spec": spec, "proc": spawn(name, spec), "respawn_at": 0.0, "fails": [], "rest_until": 0.0}
                        say("%sstarted by the policy: worker %d takes %s" % (label(name), slots[name]["proc"].pid, ", ".join(spec["kinds"])))
                    elif slots[name]["spec"] != spec:
                        slots[name]["spec"] = spec
                        if name:
                            forget_pool_state(name)
                        pending[name] = "the policy changed"

            # the host's drain file hands over every worker: the default worker reads it as its own drain file (below);
            # with pools each pool is handed over once per drain file (its signature), as soon as the caps allow
            drain_now = _file_sig(home / "drain")
            if len(slots) > 1 and drain_now is not None and drain_now != drain_done:
                drain_done = drain_now
                for name in slots:
                    if name:
                        pending.setdefault(name, "the drain file")
            for name, slot in sorted(slots.items()):
                proc = slot["proc"]
                if proc is None:
                    if leaving or now_ts < max(slot["respawn_at"], slot["rest_until"]):
                        continue
                    slot["proc"] = spawn(name, slot["spec"])
                    say("%sactive worker restarted (previous exit %s -> pid %d)" % (label(name), slot.get("rc"), slot["proc"].pid))
                    continue
                if proc.poll() is not None:
                    rc = proc.returncode
                    forget_pool_state(name)
                    try:
                        (slot_home(name) / "handover.json").unlink()
                    except OSError:
                        pass
                    for line in Host(args.fleet, args.data, say=say).recover(skip_live=True):
                        say(line)
                    slot.update(proc=None, rc=rc, respawn_at=now_ts + (0.5 if rc == 0 else 1.5))
                    if name and rc != 0:
                        slot["fails"] = [t for t in slot["fails"] if now_ts - t < POOL_FAIL_WINDOW] + [now_ts]
                        if len(slot["fails"]) >= POOL_FAILS:
                            slot["rest_until"], slot["fails"] = now_ts + POOL_REST, []
                            say("%sits worker failed %d times in %d s: it rests %d s and the default worker takes its kinds" % (
                                label(name), POOL_FAILS, POOL_FAIL_WINDOW, POOL_REST))
                    continue
                reason = ""
                ho_path = slot_home(name) / "handover.json"
                ho = read_json(ho_path, None) if ho_path.exists() else None
                if isinstance(ho, dict) and ho.get("pid") == proc.pid:
                    reason = str(ho.get("reason") or "module changed")
                elif (slot_home(name) / "drain").exists():
                    reason = "the drain file"
                elif name in pending:
                    reason = pending[name]
                if reason and handover(name, reason):
                    pending.pop(name, None)

            # a change of runhost.py hands over every worker (each also asks for it itself: it watches this file)
            now_sig = _file_sig(script)
            if now_sig != script_sig:
                script_sig = now_sig
                script_changed_at = time.time()
            if script_changed_at and (time.time() - script_changed_at) >= debounce:
                script_changed_at = 0.0
                for name in slots:
                    pending.setdefault(name, "runhost.py changed on disk")
            time.sleep(min(0.5, float(os.environ.get("FLEET_HOST_EVERY") or EVERY)))
    finally:
        procs = [p for p in [s["proc"] for s in slots.values()] + [e["proc"] for e in retiring] if p is not None and p.poll() is None]
        for p in procs:
            try:
                p.terminate()
            except OSError:
                pass
        limit = time.time() + 12.0
        while time.time() < limit and any(p.poll() is None for p in procs):
            time.sleep(0.1)
        for p in procs:
            if p.poll() is None:
                try:
                    p.kill()
                except OSError:
                    pass
                p.wait()
        stale_files = list(home.glob("retiring.*.json")) + [home / "handover.json"]
        stale_files += list(home.glob("pools/*/state.json")) + list(home.glob("pools/*/handover.json"))
        for stale in stale_files:
            try:
                stale.unlink()
            except OSError:
                pass
        say("host supervisor stopped cleanly")
    return 0


def main():
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Fly the runs the dispatcher hands over, each as a thread.")
    parser.add_argument("--fleet", default=str(here))
    parser.add_argument("--data", default="/srv/collective/data")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--pool", default="", help=argparse.SUPPRESS)        # a pool worker: its name and its kinds
    parser.add_argument("--kinds", default="", help=argparse.SUPPRESS)
    args = parser.parse_args()
    sys.path.insert(0, str(here))
    import division                               # who is asking
    kind, _name = division.member()
    if kind != "service":
        sys.exit("REFUSED: the host is a service (the shelf's `runhost`), never a member's shell: a second host would free the pilots of the first one's runs.")

    def say(text):
        print(stamp(), text, flush=True)

    if args.worker:
        return _run_worker(args, say)
    return _run_parent(args, say)


if __name__ == "__main__":
    sys.exit(main())
