#!/usr/bin/env python3
"""Process-wide single-flight TTL cache & immutable read.db opener for threaded runhost runners.

WHAT:
  Provides `ro_db(db_path)` (opens read.db with `mode=ro&immutable=1` so SQLite never emits
  POSIX fcntl byte-range lock storms across gVisor 9p/gofer) and `cached(key, ttl_s, loader)`
  (single-flight per-key lock + TTL cache stored in `sys.modules["worldcache"]`), and `stats()`
  (per world: loads, seconds spent loading, stale values served) for the run host's state file.

WHY:
  `runhost.py` executes every ship runner thread via `exec(code, fresh_scope)` so module-level
  dicts inside runner scripts are discarded per thread, while imported modules in `sys.modules`
  are shared process-wide. Without `worldcache.py` and `&immutable=1`, 400 concurrent AutoNet
  threads independently scanned the 194 MB `read.db` and 996 route files, pinning 550+ deleted
  `read.db` FDs and stalling startups for 15-30+ minutes under the Python GIL.
  2026-12-02 (measured in the runner): a world that loads in 0.15-0.8 s alone took 16 to over 30 s inside the
  worker, because every blocking call of a loader (a row step of SQLite, a file read) gives the interpreter lock
  away and waits for it again behind the CPU-bound threads (one spinning thread made a 0.04 s read of 16,000 rows
  take 5.9 s; four made it take over 200 s). So a reload must be rare and nobody may queue behind it; and the cache
  must never drop a world because many small keys came in (it used to clear itself whole at 256 keys, and the
  per-run hop walks of the haulers filled 256 keys all the time), nor drop a lock a loader holds (which let two
  threads load the same world at once).

HOW:
  - A fresh value is returned at once. With stale_s > 0, an expired value (or the newest value of its `family`:
    the same world under an older input signature) is served while ONE thread reloads; the reload lock is the
    family's, so a new store copy every three minutes never starts a second reload of a world still loading. A
    value older than ttl + stale_s is reloaded by the caller that finds the lock free; the others, while that
    reload is in flight, still get it up to STALE_MAX_S old (2026-12-02: 121 of 164 sampled hauler stacks stood
    behind one reload of the order books, which took minutes in the worker). Only a world with no copy to serve
    (never loaded, or older than STALE_MAX_S) is waited for, and who waited takes what was loaded meanwhile
    under any key of the family: one load frees every waiter.
  - A family keeps one copy in memory: loading a new key of a family drops the key it replaces.
  - Above _MAX_ENTRIES keys the long-expired go first, then the plain keys that expire first; a family's copy last.
  - The lock table is pruned of locks nobody holds and no cached key names; it is never cleared whole.

USAGE:
  import worldcache
  con = worldcache.ro_db(db_path)
  world = worldcache.cached(("mine_world", str(data), worldcache.db_sig(data)), 25.0, _load)
  # a heavy world many threads share: nobody queues behind its reload (stale-while-revalidate)
  world = worldcache.cached(key, 25.0, _load, stale_s=worldcache.STALE_S, family=("mine_world", str(data)))

Stdlib only. ASCII only.
"""

import json
import os
import sqlite3
import threading
import time
import urllib.parse
from pathlib import Path

_META_LOCK = threading.Lock()
_KEY_LOCKS = {}      # lock key (a cache key, or ("family", family)) -> Lock
_CACHE = {}          # key -> (expires_at, value, family)
_FAMILY = {}         # family -> (loaded_at, ttl_s, value, key): the newest value loaded under any key of the family
_STATS = {}          # world name (first item of the key) -> [loads, seconds loading, stale values served]
_MAX_ENTRIES = 256
STALE_S = 120.0      # how long past its TTL a shared world may still be served while one thread reloads it
STALE_MAX_S = 900.0  # while a reload is in flight, the last value up to this age serves (nobody waits behind it)


def file_sig(path):
    """Return (mtime_ns, ctime_ns, size) for `path`, or None if absent."""
    try:
        st = os.stat(str(path))
        return (st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    except OSError:
        return None


def db_sig(data_dir):
    """Signature of `<data_dir>/store/read.db` so atomic store replacements invalidate cache."""
    return file_sig(Path(data_dir) / "store" / "read.db")


def ro_db(db_path, timeout=3.0):
    """Open an immutable read-only SQLite connection to `read.db` (zero fcntl lock storms)."""
    p = Path(db_path)
    try:
        resolved = p.resolve()
    except OSError:
        resolved = p
    uri = "file:%s?mode=ro&immutable=1" % urllib.parse.quote(str(resolved))
    return sqlite3.connect(uri, uri=True, timeout=timeout)


def _name(key):
    return str(key[0]) if isinstance(key, tuple) and key else str(key)


def _count(name, loads=0, seconds=0.0, stale=0):
    """Telemetry only: unlocked, so two threads may lose one count between them."""
    row = _STATS.get(name)
    if row is None:
        row = _STATS.setdefault(name, [0, 0.0, 0])
    row[0] += loads
    row[1] += seconds
    row[2] += stale


def _prune_locks():
    """Drop the locks nobody holds and no cached key or family names (the caller holds _META_LOCK). A held lock is
    never dropped: a second lock for the same key would let a second thread load the same world at once."""
    live = set(_CACHE)
    live.update(("family", fam) for fam in _FAMILY)
    for k in [k for k, lk in _KEY_LOCKS.items() if k not in live and not lk.locked()]:
        del _KEY_LOCKS[k]


def _lock_for(key):
    with _META_LOCK:
        lk = _KEY_LOCKS.get(key)
        if lk is None:
            if len(_KEY_LOCKS) >= _MAX_ENTRIES * 2:
                _prune_locks()
            lk = threading.Lock()
            _KEY_LOCKS[key] = lk
        return lk


def _evict(now):
    """Bring _CACHE under _MAX_ENTRIES (the caller holds _META_LOCK): first the keys expired more than STALE_S ago,
    then the plain keys that expire first, a family's copy last (the family's newest value stays in _FAMILY)."""
    for k in [k for k, v in _CACHE.items() if v[0] + STALE_S <= now]:
        _CACHE.pop(k, None)
    over = len(_CACHE) - (_MAX_ENTRIES * 7) // 8
    if over > 0 and len(_CACHE) > _MAX_ENTRIES:
        for k, _v in sorted(_CACHE.items(), key=lambda kv: (kv[1][2] is not None, kv[1][0]))[:over]:
            _CACHE.pop(k, None)


def _store(key, ttl_s, val, family):
    done = time.monotonic()
    with _META_LOCK:
        if family is not None:
            prev = _FAMILY.get(family)
            if prev is not None and prev[3] != key:
                _CACHE.pop(prev[3], None)            # the copy this one replaces: one copy of a world in memory
            _FAMILY[family] = (done, float(ttl_s), val, key)
            if len(_FAMILY) > _MAX_ENTRIES:
                for fam, _v in sorted(_FAMILY.items(), key=lambda kv: kv[1][0])[:len(_FAMILY) - _MAX_ENTRIES]:
                    _FAMILY.pop(fam, None)
        _CACHE[key] = (done + float(ttl_s), val, family)
        if len(_CACHE) > _MAX_ENTRIES:
            _evict(done)


def _load_locked(key, ttl_s, loader, family, waited_since=None):
    """Load `key` under its lock (the caller holds it): another thread may have filled it meanwhile. A caller that
    stood waiting for the family's lock (waited_since: when it began) takes what the family loaded since then under
    any key: it is the world it asked for, loaded after it asked. Without this each waiter loaded the world again,
    because it holds the key of the store copy it saw and a load under one key drops the family's other key
    (2026-12-02: 17 haulers stood 15 minutes and more behind reloads of the order books that took 260 s each)."""
    hit = _CACHE.get(key)
    if hit is not None and time.monotonic() < hit[0]:
        return hit[1]
    if family is not None and waited_since is not None:
        fam = _FAMILY.get(family)
        if fam is not None and fam[0] >= waited_since:
            return fam[2]
    t0 = time.monotonic()
    val = loader()
    _count(_name(key), loads=1, seconds=time.monotonic() - t0)
    _store(key, ttl_s, val, family)
    return val


def cached(key, ttl_s, loader, stale_s=0.0, family=None):
    """Single-flight process-wide TTL cache: at most one thread computes `loader()` per key.

    stale_s > 0 turns on stale-while-revalidate for this call: while one thread reloads an expired key,
    every other thread gets the last value at once instead of queueing behind the reload, as long as that
    value was loaded no more than ttl_s + stale_s seconds ago. (Measured 2026-12-02 in the runner: a world
    that loads in 0.1 s alone took over 25 s among 450 threads, each row a turn at the interpreter lock,
    and one thread in four of the whole fleet stood waiting behind such a reload.)
    `family` names the keys that hold the same thing under different input signatures (a new read.db copy
    makes a new key): the family's newest value is then the stale one, so a new store copy stalls nobody,
    and the reload lock is the family's: one reload of a world at a time, whatever key started it.
    Without stale_s the call is what it always was: every caller of an expired key waits for the reload."""
    if os.environ.get("WORLDCACHE_DISABLE") == "1" or ttl_s <= 0:
        return loader()
    now = time.monotonic()
    hit = _CACHE.get(key)
    if hit is not None and now < hit[0]:
        return hit[1]
    if stale_s and float(stale_s) > 0.0:
        lk = _lock_for(("family", family) if family is not None else key)
        old, older = None, None
        if hit is not None and now < hit[0] + float(stale_s):
            old = (hit[1],)
        elif family is not None:
            fam = _FAMILY.get(family)
            if fam is not None and now < fam[0] + fam[1] + float(stale_s):
                old = (fam[2],)
            elif fam is not None and now < fam[0] + fam[1] + max(float(stale_s), STALE_MAX_S):
                older = (fam[2],)
        elif hit is not None and now < hit[0] + max(float(stale_s), STALE_MAX_S):
            older = (hit[1],)
        served = old or older
        if served is not None:
            if not lk.acquire(blocking=False):
                _count(_name(key), stale=1)
                return served[0]          # another thread is reloading this world: the last value serves
            try:
                return _load_locked(key, ttl_s, loader, family)
            finally:
                lk.release()
        with lk:                          # no copy to serve: wait for the reload in flight, and take what it loaded
            return _load_locked(key, ttl_s, loader, family, waited_since=now)
    with _lock_for(key):
        return _load_locked(key, ttl_s, loader, family)


def read_json_cached(path, default=None, ttl_s=30.0):
    """Read and parse a JSON file via `cached()`, automatically invalidated when file changes."""
    p = Path(path)
    sig = file_sig(p)
    if sig is None:
        return {} if default is None else default
    def _load():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {} if default is None else default
    return cached(("json", str(p), sig), ttl_s, _load)


def stats(top=12):
    """{world: [loads, seconds loading, stale values served]} of this process since it started, the worlds that
    spent the most seconds loading first (at most `top`): how often each world is reloaded and what that costs."""
    rows = sorted(((name, list(v)) for name, v in list(_STATS.items())), key=lambda kv: -kv[1][1])[:max(0, int(top))]
    return {name: [int(v[0]), round(float(v[1]), 1), int(v[2])] for name, v in rows}


def clear():
    """Clear all cached entries (mainly for tests)."""
    with _META_LOCK:
        _CACHE.clear()
        _FAMILY.clear()
        _STATS.clear()
