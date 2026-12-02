#!/usr/bin/env python3
"""Process-wide single-flight TTL cache & immutable read.db opener for threaded runhost runners.

WHAT:
  Provides `ro_db(db_path)` (opens read.db with `mode=ro&immutable=1` so SQLite never emits
  POSIX fcntl byte-range lock storms across gVisor 9p/gofer) and `cached(key, ttl_s, loader)`
  (single-flight per-key lock + TTL cache stored in `sys.modules["worldcache"]`).

WHY:
  `runhost.py` executes every ship runner thread via `exec(code, fresh_scope)` so module-level
  dicts inside runner scripts are discarded per thread, while imported modules in `sys.modules`
  are shared process-wide. Without `worldcache.py` and `&immutable=1`, 400 concurrent AutoNet
  threads independently scanned the 194 MB `read.db` and 996 route files, pinning 550+ deleted
  `read.db` FDs and stalling startups for 15-30+ minutes under the Python GIL.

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
_KEY_LOCKS = {}
_CACHE = {}          # key -> (expires_at, value)
_FAMILY = {}         # family -> (loaded_at, ttl_s, value): the newest value loaded under any key of the family
_MAX_ENTRIES = 256
STALE_S = 120.0      # how long past its TTL a shared world may still be served while one thread reloads it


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


def _lock_for(key):
    with _META_LOCK:
        lk = _KEY_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            if len(_KEY_LOCKS) > _MAX_ENTRIES * 2:
                _KEY_LOCKS.clear()
            _KEY_LOCKS[key] = lk
        return lk


def _load_locked(key, ttl_s, loader, family):
    """Load `key` under its lock (the caller holds it): another thread may have filled it meanwhile."""
    hit = _CACHE.get(key)
    if hit is not None and time.monotonic() < hit[0]:
        return hit[1]
    val = loader()
    if len(_CACHE) >= _MAX_ENTRIES:
        cutoff = time.monotonic()
        stale = [k for k, v in list(_CACHE.items()) if cutoff >= v[0]]
        for k in stale:
            _CACHE.pop(k, None)
        if len(_CACHE) >= _MAX_ENTRIES:
            _CACHE.clear()
    done = time.monotonic()
    _CACHE[key] = (done + float(ttl_s), val)
    if family is not None:
        if len(_FAMILY) >= _MAX_ENTRIES:
            _FAMILY.clear()
        _FAMILY[family] = (done, float(ttl_s), val)
    return val


def cached(key, ttl_s, loader, stale_s=0.0, family=None):
    """Single-flight process-wide TTL cache: at most one thread computes `loader()` per key.

    stale_s > 0 turns on stale-while-revalidate for this call: while one thread reloads an expired key,
    every other thread gets the last value at once instead of queueing behind the reload, as long as that
    value was loaded no more than ttl_s + stale_s seconds ago. (Measured 2026-12-02 in the runner: a world
    that loads in 0.1 s alone took over 25 s among 450 threads, each row a turn at the interpreter lock,
    and one thread in four of the whole fleet stood waiting behind such a reload.)
    `family` names the keys that hold the same thing under different input signatures (a new read.db copy
    makes a new key): the family's newest value is then the stale one, so a new store copy stalls nobody.
    Without stale_s the call is what it always was: every caller of an expired key waits for the reload."""
    if os.environ.get("WORLDCACHE_DISABLE") == "1" or ttl_s <= 0:
        return loader()
    now = time.monotonic()
    hit = _CACHE.get(key)
    if hit is not None and now < hit[0]:
        return hit[1]
    lk = _lock_for(key)
    if stale_s and float(stale_s) > 0.0:
        old = None
        if hit is not None and now < hit[0] + float(stale_s):
            old = hit[1:]
        elif family is not None:
            fam = _FAMILY.get(family)
            if fam is not None and now < fam[0] + fam[1] + float(stale_s):
                old = fam[2:]
        if old is not None:
            if not lk.acquire(blocking=False):
                return old[0]             # another thread is reloading this key: the last value serves
            try:
                return _load_locked(key, ttl_s, loader, family)
            finally:
                lk.release()
    with lk:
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


def clear():
    """Clear all cached entries (mainly for tests)."""
    with _META_LOCK:
        _CACHE.clear()
        _FAMILY.clear()
