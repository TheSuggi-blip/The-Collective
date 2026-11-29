#!/usr/bin/env python3
"""scoutcache.py -- stale-while-revalidate cache shared by every Intel scout thread (census_net.py, census.py).

WHAT:
  `swr(key, ttl_s, loader)` returns a cached value shared process-wide. A fresh value is returned at once; an
  expired value is ALSO returned at once while one daemon thread rebuilds it in the background, so no scout
  ever waits on a rebuild. Only the very first (cold) call per key blocks, single-flight via worldcache.
  `note_scan(data_dir, system_id)` / `recent_scans(data_dir)` keep a shared {system: epoch} map of systems our
  scouts just read, so the scheduler sees a fresh scan instantly instead of waiting for the next disk sweep.

WHY (2026-11-29):
  runhost.py flies ~480 runs as threads of ONE Python process whose GIL sits at ~110% CPU. Each scout leg
  re-scanned 499 scouting files, 493 order files, parsed the 500-row manifest and galaxy chart, and re-ran
  read.db queries; the census world cache was keyed on read.db's signature (republished every ~90 s), so
  every publish made all scouts queue behind one GIL-starved rebuild. Live result: 2-5 minute dead gaps
  between 1-hop legs (standalone process scouts: ~1 s), legs starting in synchronized bursts, 73 m median
  galaxy freshness. Values live on the `worldcache` module object, which every runhost thread shares.

USAGE:
  import scoutcache
  world = scoutcache.swr(("census_world", str(data)), 90.0, build)
  scoutcache.note_scan(data, "sol")

Stdlib only. ASCII only.
"""

import os
import threading
import time

import worldcache as _wc


def _state():
    d = _wc.__dict__
    st = d.get("_scout_swr_state")
    if st is None:
        st = d.setdefault("_scout_swr_state", {"vals": {}, "busy": set(), "lock": threading.Lock(), "recent": {}})
    return st


def swr(key, ttl_s, loader):
    """Stale-while-revalidate: never block a caller on a rebuild once a value exists for `key`."""
    if os.environ.get("WORLDCACHE_DISABLE") == "1" or ttl_s <= 0:
        return loader()
    st = _state()
    vals = st["vals"]
    ent = vals.get(key)
    now = time.monotonic()
    if ent is not None and now < ent[1]:
        return ent[0]
    if ent is not None:
        with st["lock"]:
            start = key not in st["busy"]
            if start:
                st["busy"].add(key)
        if start:
            old = ent[0]

            def _refresh():
                try:
                    vals[key] = (loader(), time.monotonic() + float(ttl_s))
                except Exception:
                    vals[key] = (old, time.monotonic() + min(30.0, float(ttl_s)))
                finally:
                    with st["lock"]:
                        st["busy"].discard(key)

            try:
                threading.Thread(target=_refresh, name="scoutcache-refresh", daemon=True).start()
            except RuntimeError:
                with st["lock"]:
                    st["busy"].discard(key)
        return ent[0]
    val = _wc.cached(("scoutcache_cold",) + tuple(key), 2.0, loader)
    vals[key] = (val, time.monotonic() + float(ttl_s))
    return val


def note_scan(data_dir, system_id, at=None):
    """Record that one of our scouts just read `system_id` (epoch seconds)."""
    if not system_id:
        return
    rec = _state()["recent"].setdefault(str(data_dir), {})
    rec[str(system_id)] = float(time.time() if at is None else at)
    if len(rec) > 4000:
        cut = time.time() - 7200.0
        for k in [k for k, v in list(rec.items()) if v < cut]:
            rec.pop(k, None)


def recent_scans(data_dir):
    """{system_id: epoch} of systems our scouts read in this process (copy)."""
    return dict(_state()["recent"].get(str(data_dir)) or {})


def clear():
    """Drop every cached value (tests)."""
    st = _state()
    st["vals"].clear()
    st["recent"].clear()
