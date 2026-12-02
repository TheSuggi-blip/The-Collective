#!/usr/bin/env python3
"""bursar.py -- dynamic multi-station Station Bursar runner for Trade division.

WHAT: policy-driven runner (`game/bursar-policy.json`, owned & tunable by Mercury/Unity).
      Each Trade ship that runs `bursar.py`:
        1. Atomically claims 1 unstaffed policed Exchange station in data/fleet/bursar_claims.json
           (capped at policy.max_per_station, default 1; prefers current docked station at 0 fuel,
           then pilot's birth empire, ordered by market depth and staleness).
        2. Travels safely and docks (`prepare-at-station` with refuel).
        3. Runs a zero-fuel Station Bursar watch loop for `--minutes` (default 30):
           - Refreshes live `data/market/<base>.json` and `data/missions/<base>.json` for free.
           - Liquidates unreserved local surplus (hits strong bids immediately or posts/reprices
             resting `sell_order` undercutting competing asks above floor; never sells reserved mats).
           - Places/maintains wholesale `buy_order` procurement walls for open `needs.tsv`
             bottlenecks within Mercury's escrow & unit-price ceiling policy.
           - With the buy lane off (`buy.enabled` false, `buy.unwind_when_off` true, the default) it
             unwinds instead: cancels its own open buy orders where it docks (escrow back to the wallet;
             the game cancels only docked at the order's station) and claims a station where it still
             holds buy orders first, past the one-a-station cap, without taking another pilot's claim.
        4. Releases its claim cleanly (staying docked so the next cycle re-claims the same station
           at 0 fuel) and records one row in data/routes/runs.jsonl.

USAGE:
  bursar.py <pilot> [--minutes 30] [--route bursar-network] [--policy game/bursar-policy.json]
            [--station system:poi:base]

Stdlib only. ASCII only.
"""
import atexit
import fcntl
import json
import math
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.parse
import zlib
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import division
import fuelplan
import gate

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
DATA = Path(os.environ.get("FLEET_DATA_ROOT") or "/srv/collective/data")
TICK = 11
PROTECTED_ITEMS = frozenset(("fuel_cell", "antimatter_containment_cell", "repair_kit", "hull_patch"))

DEFAULT_POLICY = {
    "max_per_station": 1,
    "policed_only": True,
    "stay_in_empire_first": True,
    "cycle_minutes": 30,
    "poll_interval_s": 120,
    "min_cash_keep": 20000,
    "buy": {
        "enabled": True,
        "max_escrow_per_station": 0,
        "max_orders_per_station": 4,
        "max_units_per_order": 200,
        "max_unit_price_ratio": 0.90,
        "outbid_cr": 1,
        "use_needs_tsv": True,
        "extra_items": [],
        "unwind_when_off": True,
    },
    "sell": {
        "enabled": True,
        "max_orders_per_station": 8,
        "undercut_cr": 1,
        "min_price_ratio": 0.75,
        "instant_hit_bid_ratio": 0.85,
        "respect_reserve": True,
        "stale_step_minutes": 45,
        "stale_step_pct": 0.04,
        "stale_step_jitter": 0.2,
        "reprice_above_fair_mult": 1.5,
        "collapsed_fair_max": 10.0,
        "collapsed_catalog_min": 50,
        "collapsed_floor_catalog_ratio": 0.5,
        "cancel_sells_on_relocate": True,
        "manage_listed": True,
        "undercut_min_qty": 5,
        "undercut_min_share": 0.15,
        "ledger_ttl_s": 172800,
        "remote_sync_minutes": 60,
    },
    "station_tenure": {
        "enabled": True,
        "park_ttl_s": 600,
        "mm_role_min_book_items": 5,
        "stay_min_stock_cr": 500,
        "relocate_min_stock_cr": 20000,
        "fuel_reserve_jumps": 1,
    },
    "backoff": {
        "base_s": 300,
        "max_s": 3600,
    },
    "exclude_stations": [],
    "priority_stations": [],
}


def utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("%s.%d.%d.tmp" % (path.name, os.getpid(), threading.get_ident()))
    tmp.write_text(json.dumps(value, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _call_json(method, path, payload=None, timeout=120):
    st, txt = gate.call(method, path, payload, timeout=timeout)
    if isinstance(txt, (dict, list)):
        return st, txt
    try:
        return st, json.loads(txt or "{}")
    except (TypeError, ValueError):
        return st, {"error": str(txt)[:200]}


def load_policy(policy_path=None):
    merged = json.loads(json.dumps(DEFAULT_POLICY))
    path = Path(policy_path) if policy_path else (ROOT / "bursar-policy.json")
    if not path.is_absolute():
        path = REPO / path
    raw = read_json(path, {})
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, dict) and isinstance(merged.get(k), dict):
                merged[k].update(v)
            else:
                merged[k] = v
    return merged


def ship_file_name(pilot):
    return (re.sub(r"[^A-Za-z0-9_.-]", "_", str(pilot))[:60] or "pilot") + ".json"


def _fresh_orders(data, now_t=None):
    now_t = time.time() if now_t is None else now_t
    out = {}
    odir = Path(data) / "fleet" / "orders"
    if not odir.is_dir():
        return out
    for p in odir.glob("*.json"):
        try:
            if now_t - p.stat().st_mtime > 1200:
                continue
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict) and d.get("pilot") and d.get("what"):
                out[str(d["pilot"])] = str(d["what"])
        except (OSError, ValueError):
            continue
    return out


def _static_bursar_bases(repo_root, orders):
    counts = {}
    rdir = Path(repo_root) / "game" / "routes"
    if not rdir.is_dir():
        return counts
    cache = {}
    for _pilot, what in orders.items():
        if not isinstance(what, str) or not what.startswith("circuit "):
            continue
        rid = what.split(" ", 1)[1]
        if rid not in cache:
            base = ""
            rd = read_json(rdir / (rid + ".json"), None)
            if isinstance(rd, dict):
                stops = rd.get("stops") or []
                has_ord = any(isinstance(s, dict) and ("sell_order" in s or "buy_order" in s) for s in stops)
                req = rd.get("requires") if isinstance(rd.get("requires"), dict) else {}
                is_desk = bool(req.get("docked_at")) or any(isinstance(s, dict) and s.get("watch_minutes") for s in stops) or ("bursar" in rid)
                if has_ord and is_desk:
                    at0 = str(stops[0].get("at") or "") if stops and isinstance(stops[0], dict) else ""
                    base = at0.split(":")[-1] if ":" in at0 else str(req.get("docked_at") or "")
            cache[rid] = base
        if cache[rid]:
            counts[cache[rid]] = counts.get(cache[rid], 0) + 1
    return counts


def load_exchange_stations(data, policed_only=True, exclude_strongholds=True, exclude_pirates=True, pirate_avoid_hours=6.0, include_empty_neutral=False, priority_bases=None):
    import worldcache as _wc
    p_sig = tuple(sorted(str(x) for x in (priority_bases or ())))
    ck = ("bursar_stations", str(data), _wc.db_sig(data), bool(policed_only), bool(exclude_strongholds),
          bool(exclude_pirates), float(pirate_avoid_hours or 6.0), bool(include_empty_neutral), p_sig)
    return _wc.cached(ck, 240.0, lambda: _load_exchange_stations_uncached(data, policed_only, exclude_strongholds, exclude_pirates, pirate_avoid_hours, include_empty_neutral, priority_bases=p_sig),
                      stale_s=_wc.STALE_S, family=ck[:2] + ck[3:])


def _load_exchange_stations_uncached(data, policed_only=True, exclude_strongholds=True, exclude_pirates=True, pirate_avoid_hours=6.0, include_empty_neutral=False, priority_bases=None):
    prio_set = set(str(x) for x in (priority_bases or ()))
    db = Path(data) / "store" / "read.db"
    stations = []
    if db.is_file():
        con = None
        try:
            import worldcache as _wc; con = _wc.ro_db(db, timeout=3.0)
            con.row_factory = sqlite3.Row
            tbls = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            pirate_sys = set()
            if exclude_pirates and "observations" in tbls:
                cutoff = time.time() - float(pirate_avoid_hours or 6.0) * 3600.0
                for pr in con.execute("SELECT DISTINCT subject FROM observations WHERE kind = 'pirate' AND t >= ?", (cutoff,)):
                    if pr[0]:
                        pirate_sys.add(str(pr[0]).split(":", 1)[0])
            outpost_names = set()
            if "stations" in tbls:
                for st_sys, st_nm, st_kind, st_tag in con.execute("SELECT system, name, COALESCE(kind,''), COALESCE(tag,'') FROM stations"):
                    if str(st_kind or "").lower() == "outpost" or (str(st_tag or "") and str(st_tag or "").upper() != "CLTV" and str(st_kind or "").lower() != "station"):
                        outpost_names.add((str(st_sys or ""), str(st_nm or "")))
            if {"places", "systems"} <= tbls:
                scols = {r[1] for r in con.execute("PRAGMA table_info(systems)").fetchall()}
                strg_expr = "COALESCE(s.stronghold, 0)" if "stronghold" in scols else "0"
                if "books" in tbls:
                    rows = con.execute(f"""
                        SELECT p.base, p.system, p.poi, COALESCE(p.name, '') AS pname, COALESCE(s.empire, '') AS empire,
                               {strg_expr} AS stronghold,
                               COALESCE(SUM(COALESCE(b.bid,0)*COALESCE(b.bid_qty,0) + COALESCE(b.ask,0)*COALESCE(b.ask_qty,0)), 0) AS depth,
                               MAX(COALESCE(b.t, 0)) AS book_t,
                               COUNT(b.item) AS items_n
                        FROM places p
                        LEFT JOIN systems s ON s.id = p.system
                        LEFT JOIN books b ON b.base = p.base
                        WHERE COALESCE(p.base, '') != ''
                        GROUP BY p.base, p.system, p.poi, s.empire
                    """).fetchall()
                else:
                    rows = con.execute(f"""
                        SELECT p.base, p.system, p.poi, COALESCE(p.name, '') AS pname, COALESCE(s.empire, '') AS empire,
                               {strg_expr} AS stronghold,
                               0 AS depth, 0 AS book_t, 0 AS items_n
                        FROM places p
                        LEFT JOIN systems s ON s.id = p.system
                        WHERE COALESCE(p.base, '') != ''
                    """).fetchall()
                seen = set()
                for r in rows:
                    b = str(r["base"] or "")
                    if not b or b in seen:
                        continue
                    if (str(r["system"] or ""), str(r["pname"] or "")) in outpost_names:
                        continue
                    emp = str(r["empire"] or "").strip().lower()
                    if exclude_strongholds and int(r["stronghold"] or 0):
                        continue
                    if exclude_pirates and str(r["system"] or "") in pirate_sys:
                        continue
                    if policed_only and not emp:
                        continue
                    if not emp and not include_empty_neutral and int(r["items_n"] or 0) <= 0 and b not in prio_set:
                        continue
                    seen.add(b)
                    stations.append({
                        "base": b, "system": str(r["system"] or ""), "poi": str(r["poi"] or ""),
                        "empire": emp, "depth": float(r["depth"] or 0.0),
                        "book_t": float(r["book_t"] or 0.0), "items_n": int(r["items_n"] or 0),
                    })
        except sqlite3.Error:
            pass
        finally:
            if con is not None:
                con.close()
    return stations


def _bfs_hops(lanes, src, dst):
    if not src or not dst:
        return None
    if src == dst:
        return 0
    seen = {src: 0}
    q = [src]
    while q:
        cur = q.pop(0)
        d = seen[cur]
        if d >= 60:
            continue
        for nxt in lanes.get(cur) or []:
            if nxt == dst:
                return d + 1
            if nxt not in seen:
                seen[nxt] = d + 1
                q.append(nxt)
    return None


ORDER_HINT = re.compile(r"(\d+) buy orders? and \d+ sell orders? on the market at (.+?) \(")


def order_stations(text):
    """(buy orders, stations) from the hint of view_orders: '2 buy orders and 1 sell order on the market at a, b (...)'."""
    m = ORDER_HINT.search(str(text or ""))
    if not m:
        return 0, []
    return int(m.group(1)), [s.strip() for s in m.group(2).split(",") if s.strip()]


def _fuel_reach(pilot_info, policy):
    """(fuel or None, fuel per jump, fuel kept for docking plus reserve jumps) of a desk from its ship file."""
    info = pilot_info if isinstance(pilot_info, dict) else {}
    fuel = info.get("fuel")
    if isinstance(fuel, bool) or not isinstance(fuel, (int, float)):
        return None, 0.0, 0.0
    ten = (policy.get("station_tenure") or {}) if isinstance(policy, dict) else {}
    per_jump = float(fuelplan.ship_jump_cost(info))
    res_j = float(ten.get("fuel_reserve_jumps") if ten.get("fuel_reserve_jumps") is not None else 1)
    return float(fuel), per_jump, float(fuelplan.ship_dock_reserve(info)) + per_jump * max(0.0, res_j)


def claim_station(data, repo_root, pilot, pilot_info, policy, explicit_station=None, now_t=None, unwind_bases=None, diag=None):
    """Claim one station for this desk; None when none can be served.

    Tenure rule (policy.station_tenure): a desk docked at a valid exchange station with a free seat keeps it
    while it has work there (our open orders, its own sellable stock, or a market-making role); with no work it
    keeps a seat it holds alone unless unserved stock of value (>= relocate_min_stock_cr) is in reach, and then
    relocates toward that stock, largest value first. An idle desk on a shared seat takes the normal scoring.
    A desk in space (stranded, new) takes the best station its fuel reaches. No candidate is ever chosen
    whose trip needs more fuel than the tank holds (jumps x per-jump fuel + dock reserve + reserve jumps).
    `diag` (a dict) receives why: stay / fuel_skipped / need_min / fuel."""
    now_t = time.time() if now_t is None else now_t
    diag = diag if isinstance(diag, dict) else {}
    fdir = Path(data) / "fleet"
    fdir.mkdir(parents=True, exist_ok=True)
    lock_path = fdir / "bursar_claims.lock"
    claims_path = fdir / "bursar_claims.json"
    max_per = max(1, int(policy.get("max_per_station") or 1))
    ttl = max(3600, int(float(policy.get("cycle_minutes") or 30) * 60 * 3.0))
    exclude = set(str(x) for x in (policy.get("exclude_stations") or []))
    blk_doc = read_json(fdir / "bursar_blocked.json", {})
    if isinstance(blk_doc, dict):
        for _bk, _buntil in blk_doc.items():
            if float(_buntil or 0) > now_t:
                exclude.add(str(_bk))
    priority = set(str(x) for x in (policy.get("priority_stations") or []))
    _owned_station_bases = set()
    _officers_set = set()
    try:
        _emp_b = read_json(Path(data) / "empire" / "empire.json", {})
        if isinstance(_emp_b, dict):
            for _m in (_emp_b.get("members") or []):
                if isinstance(_m, dict) and str(_m.get("role") or _m.get("rank") or "").lower() in ("leader", "officer"):
                    _mn = str(_m.get("username") or _m.get("name") or _m.get("pilot") or "")
                    if _mn:
                        _officers_set.add(_mn)
            for _ob in (_emp_b.get("bases") or []):
                if isinstance(_ob, dict) and str(_ob.get("kind") or "").lower() == "station" and _ob.get("base"):
                    _owned_station_bases.add(str(_ob["base"]))
    except Exception:
        pass
    _is_officer = str(pilot) in _officers_set

    # Preload read-only world inputs OUTSIDE bursar_claims.lock (3000x faster, eliminates lock pileups!)
    orders = _fresh_orders(data, now_t)
    static_counts = _static_bursar_bases(repo_root, orders)
    stations = []
    lanes = {}
    if not explicit_station:
        stations = load_exchange_stations(
            data,
            policed_only=bool(policy.get("policed_only", True)),
            exclude_strongholds=bool(policy.get("exclude_strongholds", True)),
            exclude_pirates=bool(policy.get("exclude_pirates", True)),
            pirate_avoid_hours=float(policy.get("pirate_avoid_hours") or 6.0),
            include_empty_neutral=bool(policy.get("include_empty_neutral_stations", False)),
            priority_bases=priority,
        )
        try:
            lanes = fuelplan.chart(Path(repo_root) / "game")[0]
        except Exception:
            lanes = {}

    # Station tenure inputs, also read OUTSIDE the lock: work at the current dock and unserved stock values.
    ten = (policy.get("station_tenure") or {}) if isinstance(policy, dict) else {}
    ten_on = bool(ten.get("enabled", True)) if isinstance(ten, dict) else False
    reloc_min = float(ten.get("relocate_min_stock_cr") if ten.get("relocate_min_stock_cr") is not None else 20000)
    st_by_base = {s["base"]: s for s in stations}
    cur_base0 = str((pilot_info or {}).get("base") or (pilot_info or {}).get("docked") or "")
    stay_why = ""
    own_vals, fac_vals = {}, {}
    if ten_on and stations:
        if cur_base0 and cur_base0 in st_by_base:
            try:
                stay_why = _desk_work_here(data, pilot, cur_base0, policy, st_by_base.get(cur_base0))
            except Exception:
                stay_why = ""
        try:
            _own_all, fac_vals = _stock_values(data)
            own_vals = dict((_own_all or {}).get(str(pilot)) or {})
        except Exception:
            own_vals, fac_vals = {}, {}
    fuel_now, per_jump, fuel_res = _fuel_reach(pilot_info, policy) if ten_on else (None, 0.0, 0.0)

    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            claims = read_json(claims_path, {})
            if not isinstance(claims, dict):
                claims = {}
            cleaned = {}
            for b_id, rec in (claims.items() if isinstance(claims, dict) else ()):
                if not isinstance(rec, dict):
                    continue
                raw_holders = rec.get("holders") if isinstance(rec.get("holders"), dict) else None
                if raw_holders is None:
                    h0 = str(rec.get("pilot") or "")
                    at0 = float(rec.get("claimed_at") or 0)
                    raw_holders = {h0: at0} if h0 else {}
                parked_r = rec.get("parked") if isinstance(rec.get("parked"), dict) else {}
                kept_h = {}
                for h_nm, h_at in raw_holders.items():
                    h_s = str(h_nm or "")
                    at_f = float(h_at or 0)
                    is_parked = float(parked_r.get(h_s) or 0) > now_t
                    if not h_s or h_s == pilot or ((now_t - at_f) > ttl and not is_parked):
                        continue
                    if str(orders.get(h_s) or "").startswith("bursar ") or (now_t - at_f) < 90 or is_parked:
                        kept_h[h_s] = int(at_f)
                if kept_h and _is_officer and str(b_id) in _owned_station_bases and not any(h in _officers_set for h in kept_h):
                    kept_h = {}
                if kept_h:
                    prim = min(kept_h.items(), key=lambda kv: (kv[1], kv[0]))[0]
                    crec = dict(rec)
                    crec["pilot"] = prim
                    crec["claimed_at"] = max(kept_h.values())
                    crec["holders"] = kept_h
                    kp = {h: int(parked_r[h]) for h in kept_h if float(parked_r.get(h) or 0) > now_t}
                    if kp:
                        crec["parked"] = kp
                    else:
                        crec.pop("parked", None)
                    cleaned[str(b_id)] = crec

            def _used_at(bid):
                rec_c = cleaned.get(bid)
                dyn = len(rec_c.get("holders") or ({rec_c["pilot"]: 1} if rec_c and rec_c.get("pilot") else {})) if isinstance(rec_c, dict) else 0
                return dyn + static_counts.get(bid, 0)

            def _put_holder(bid, sys_id, poi_id, emp_s, is_unwind=False):
                rec_out = {"pilot": pilot, "system": sys_id, "poi": poi_id, "base": bid,
                           "empire": emp_s, "claimed_at": int(now_t)}
                if is_unwind:
                    rec_out["unwind"] = True
                    if _used_at(bid) > 0:
                        return rec_out
                prev = cleaned.get(bid)
                holders = dict((prev or {}).get("holders") or {}) if isinstance(prev, dict) else {}
                holders[pilot] = int(now_t)
                stored = dict(rec_out)
                stored["pilot"] = min(holders.items(), key=lambda kv: (kv[1], kv[0]))[0]
                stored["holders"] = holders
                prev_parked = dict((prev or {}).get("parked") or {}) if isinstance(prev, dict) and isinstance(prev.get("parked"), dict) else {}
                prev_parked.pop(pilot, None)
                if prev_parked:
                    stored["parked"] = prev_parked
                cleaned[bid] = stored
                return rec_out

            if explicit_station:
                parts = str(explicit_station).split(":")
                if len(parts) == 3:
                    sys_id, poi_id, base_id = parts
                    st_cap = max(max_per, int(policy.get("priority_max_per_station") or max_per)) if base_id in priority else max_per
                    if _used_at(base_id) < st_cap:
                        rec = _put_holder(base_id, sys_id, poi_id, "")
                        write_json(claims_path, cleaned)
                        return rec
                write_json(claims_path, cleaned)
                return None

            if not stations:
                write_json(claims_path, cleaned)
                return None

            cur_sys = str((pilot_info or {}).get("system") or "")
            cur_base = str((pilot_info or {}).get("base") or (pilot_info or {}).get("docked") or "")
            p_emp = str((pilot_info or {}).get("empire") or "").strip().lower()
            stay_emp = bool(policy.get("stay_in_empire_first", True))

            # Hybrid Lockbox Staffing: [CLTV] Officer Traders get dedicated priority claim on our safe Lockbox hubs
            # so every safe Lockbox station has a permanent 24/7 Officer Bursar (<= 2m local sale or lockbox_push!).
            is_officer = _bursar_can_withdraw_faction(data, pilot)
            active_lbs = (_bursar_active_lockboxes(data) | _owned_station_bases) if is_officer else set()

            def _has_other_officer(bid):
                rec_c = cleaned.get(bid)
                if not isinstance(rec_c, dict):
                    return False
                holders_c = rec_c.get("holders") if isinstance(rec_c.get("holders"), dict) else {}
                cands_c = list(holders_c.keys())
                if rec_c.get("pilot") and rec_c["pilot"] not in cands_c:
                    cands_c.append(str(rec_c["pilot"]))
                return any(h != pilot and _bursar_can_withdraw_faction(data, h) for h in cands_c)

            unwind = set(str(x) for x in (unwind_bases or ()))

            def _cap_of(bid):
                return max(max_per, int(policy.get("priority_max_per_station") or max_per)) if bid in priority else max_per

            def _trip_ok(bid, hops_n):
                # No relocation attempt when the tank does not cover the trip (jumps x per-jump fuel + dock reserve).
                if fuel_now is None or (cur_base and bid == cur_base):
                    return True
                need = float(hops_n or 0) * per_jump + fuel_res
                if fuel_now >= need:
                    return True
                diag["fuel_skipped"] = int(diag.get("fuel_skipped") or 0) + 1
                diag["need_min"] = round(min(float(diag.get("need_min") or need), need), 1)
                diag["fuel"] = fuel_now
                return False

            def _unserved_stock(bid):
                val = float(own_vals.get(bid) or 0.0)
                if is_officer and bid in active_lbs and not _has_other_officer(bid):
                    # A lockbox with no officer desk: its faction stock by value; without any faction_storage
                    # reading the old staffing rule stands (an officer desk belongs at every active lockbox).
                    val += float(fac_vals.get(bid) or 0.0) if fac_vals else reloc_min
                return val

            # Station tenure: a docked desk keeps its valid station (its seat alone, or a shared seat where it has
            # work); it moves only toward unserved stock. An idle desk doubling up falls to the scoring below,
            # which covers unstaffed stations first.
            if ten_on and cur_base and cur_base in st_by_base and cur_base not in exclude and not (unwind - {cur_base}) \
                    and _used_at(cur_base) < _cap_of(cur_base) and (stay_why or _used_at(cur_base) == 0):
                target = None
                if not stay_why:
                    for st in stations:
                        b_id = st["base"]
                        if b_id == cur_base or b_id in exclude:
                            continue
                        # A seat is free, or it is a lockbox without an officer desk (the reserved officer seat).
                        if _used_at(b_id) >= _cap_of(b_id) and not (is_officer and b_id in active_lbs and not _has_other_officer(b_id)):
                            continue
                        s_val = _unserved_stock(b_id)
                        if s_val < reloc_min:
                            continue
                        hops = _bfs_hops(lanes, cur_sys, st["system"]) if cur_sys else 0
                        if cur_sys and lanes and hops is None:
                            continue
                        if not _trip_ok(b_id, hops or 0):
                            continue
                        key = (s_val - float(hops or 0) * 1000.0, b_id)
                        if target is None or key > target[0]:
                            target = (key, st, s_val)
                if target is None:
                    st0 = st_by_base[cur_base]
                    rec = _put_holder(cur_base, st0["system"], st0["poi"], st0.get("empire") or "")
                    rec["stay"] = stay_why or "no unserved stock in reach"
                    diag["stay"] = rec["stay"]
                    write_json(claims_path, cleaned)
                    return rec
                st1 = target[1]
                rec = _put_holder(st1["base"], st1["system"], st1["poi"], st1.get("empire") or "")
                rec["relocate"] = "stock %d cr" % int(target[2])
                diag["relocate"] = rec["relocate"]
                write_json(claims_path, cleaned)
                return rec

            best = None
            for st in stations:
                b_id = st["base"]
                if b_id in exclude:
                    continue
                used = _used_at(b_id)
                st_cap = _cap_of(b_id)
                needs_officer = bool(is_officer and b_id in active_lbs and not _has_other_officer(b_id))
                if needs_officer and used >= st_cap:
                    # Reserved +1 Officer seat so an outside-faction trader never blocks an Officer from staffing a Lockbox hub!
                    st_cap = used + 1
                if used >= st_cap and b_id not in unwind:
                    continue
                hops = _bfs_hops(lanes, cur_sys, st["system"]) if cur_sys else 0
                if cur_sys and lanes and hops is None:
                    continue
                hops = 0 if hops is None else hops
                if ten_on and not _trip_ok(b_id, hops):
                    continue
                score = 0.0
                if ten_on and used == 0:
                    s_val = _unserved_stock(b_id)
                    if s_val >= reloc_min:
                        # Unserved stock (own storage, or a lockbox with no officer desk) pulls a free desk, by value.
                        score += 200000.0 + min(80000.0, s_val / 50.0)
                if b_id in unwind:
                    score += 300000.0
                if needs_officer:
                    # Stay put if already serving as this Lockbox's Officer (zero musical chairs); else move to nearest unstaffed Lockbox!
                    # Must strictly beat non-lockbox cur_base+used==0 (~173k max) while staying below active unwind (~200k+).
                    score += 210000.0 if (cur_base and b_id == cur_base) else 185000.0
                # Always cover unstaffed safe hubs BEFORE doubling up on any already-staffed hub!
                if used == 0:
                    score += 60000.0
                if cur_base and b_id == cur_base:
                    score += 100000.0 if used == 0 else 15000.0
                if b_id in priority:
                    # Unstaffed priority vault hubs (Node Beta, Procyon, Ridgecrest, capitals) strictly beat random empty neutral hubs!
                    score += 170000.0 if used == 0 else 5000.0
                if st["empire"]:
                    score += 10000.0
                if stay_emp and p_emp and st["empire"] == p_emp:
                    score += 2000.0
                if st["items_n"] > 0:
                    score += 500.0
                score += math.log10(1.0 + max(0.0, st["depth"])) * 1500.0
                score += min(400.0, max(0.0, (now_t - st["book_t"]) / 60.0) * 2.0) if st["book_t"] > 0 else 300.0
                score -= hops * 40.0
                if best is None or score > best[0]:
                    best = (score, st)

            if best is None:
                write_json(claims_path, cleaned)
                return None
            chosen = dict(best[1])
            rec = _put_holder(chosen["base"], chosen["system"], chosen["poi"], chosen.get("empire") or "", is_unwind=(chosen["base"] in unwind))
            write_json(claims_path, cleaned)
            return rec
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def release_claim(data, pilot):
    fdir = Path(data) / "fleet"
    lock_path = fdir / "bursar_claims.lock"
    claims_path = fdir / "bursar_claims.json"
    if not claims_path.is_file():
        return
    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            claims = read_json(claims_path, {})
            if isinstance(claims, dict):
                changed = False
                for b_id in list(claims.keys()):
                    v = claims.get(b_id)
                    if not isinstance(v, dict):
                        continue
                    holders = v.get("holders") if isinstance(v.get("holders"), dict) else None
                    if isinstance(v.get("parked"), dict) and pilot in v["parked"]:
                        v["parked"].pop(pilot, None)
                        if not v["parked"]:
                            v.pop("parked", None)
                        changed = True
                    if holders is not None and pilot in holders:
                        holders.pop(pilot, None)
                        if holders:
                            v["pilot"] = min(holders.items(), key=lambda kv: (kv[1], kv[0]))[0]
                            v["holders"] = holders
                        else:
                            claims.pop(b_id, None)
                        changed = True
                    elif v.get("pilot") == pilot:
                        claims.pop(b_id, None)
                        changed = True
                if changed:
                    write_json(claims_path, claims)
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def refresh_claim(data, pilot, base_id, now_t=None):
    """Heartbeat an active Bursar claim in bursar_claims.json so live shifts never expire mid-cycle."""
    if not pilot or not base_id:
        return False
    now_t = time.time() if now_t is None else float(now_t)
    fdir = Path(data) / "fleet"
    lock_path = fdir / "bursar_claims.lock"
    claims_path = fdir / "bursar_claims.json"
    if not claims_path.is_file():
        return False
    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            claims = read_json(claims_path, {})
            if not isinstance(claims, dict):
                return False
            rec = claims.get(str(base_id))
            if not isinstance(rec, dict):
                return False
            holders = rec.get("holders") if isinstance(rec.get("holders"), dict) else None
            if holders is not None and str(pilot) in holders:
                holders[str(pilot)] = int(now_t)
                rec["holders"] = holders
                rec["claimed_at"] = max(int(v or 0) for v in holders.values())
                write_json(claims_path, claims)
                return True
            if str(rec.get("pilot") or "") == str(pilot):
                rec["claimed_at"] = int(now_t)
                write_json(claims_path, claims)
                return True
            return False
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def park_claim(data, pilot, base_id, ttl_s=600, now_t=None):
    """Keep a desk's claim across the gap between two runs (station tenure).

    The runner ends every `minutes`; the dispatcher starts the next run some 40-100 s later. Releasing the
    claim in that gap let any other desk take the station, so desks hopped stations every cycle. A parked
    holder stays in bursar_claims.json until `parked[pilot]` passes; its own next run re-claims the station."""
    if not pilot or not base_id:
        return False
    now_t = time.time() if now_t is None else float(now_t)
    fdir = Path(data) / "fleet"
    fdir.mkdir(parents=True, exist_ok=True)
    lock_path = fdir / "bursar_claims.lock"
    claims_path = fdir / "bursar_claims.json"
    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            claims = read_json(claims_path, {})
            if not isinstance(claims, dict):
                claims = {}
            rec = claims.get(str(base_id))
            if not isinstance(rec, dict):
                rec = {"pilot": str(pilot), "base": str(base_id), "claimed_at": int(now_t)}
            holders = dict(rec.get("holders") or {}) if isinstance(rec.get("holders"), dict) else {}
            if not holders and rec.get("pilot") and str(rec.get("pilot")) != str(pilot):
                holders[str(rec["pilot"])] = int(rec.get("claimed_at") or now_t)
            holders[str(pilot)] = int(now_t)
            parked = dict(rec.get("parked") or {}) if isinstance(rec.get("parked"), dict) else {}
            parked[str(pilot)] = int(now_t + max(60.0, float(ttl_s or 600)))
            rec["holders"] = holders
            rec["parked"] = parked
            rec["pilot"] = min(holders.items(), key=lambda kv: (kv[1], kv[0]))[0]
            rec["claimed_at"] = max(int(v or 0) for v in holders.values())
            rec.setdefault("base", str(base_id))
            claims[str(base_id)] = rec
            write_json(claims_path, claims)
            return True
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def _backoff_get(data, pilot, now_t=None):
    """The pilot's open back-off record {until, n, why} from data/fleet/bursar_backoff.json, or None."""
    now_t = time.time() if now_t is None else float(now_t)
    doc = read_json(Path(data) / "fleet" / "bursar_backoff.json", {})
    rec = doc.get(str(pilot)) if isinstance(doc, dict) else None
    if isinstance(rec, dict) and float(rec.get("until") or 0) > now_t:
        return rec
    return None


def _backoff_set(data, pilot, why, policy=None, now_t=None):
    """Open (or lengthen) a pilot's back-off after a failed claim or trip: base_s, doubling per failure, capped at max_s."""
    now_t = time.time() if now_t is None else float(now_t)
    cfg = ((policy or {}).get("backoff") or {}) if isinstance(policy, dict) else {}
    base_s = float(cfg.get("base_s") if cfg.get("base_s") is not None else 300)
    max_s = float(cfg.get("max_s") if cfg.get("max_s") is not None else 3600)
    if base_s <= 0:
        return None
    fdir = Path(data) / "fleet"
    fdir.mkdir(parents=True, exist_ok=True)
    with open(fdir / "bursar_backoff.lock", "a+", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            path = fdir / "bursar_backoff.json"
            doc = read_json(path, {})
            if not isinstance(doc, dict):
                doc = {}
            doc = {k: v for k, v in doc.items() if isinstance(v, dict) and float(v.get("until") or 0) > now_t - 86400.0}
            prev = doc.get(str(pilot)) if isinstance(doc.get(str(pilot)), dict) else {}
            n = int(prev.get("n") or 0) + 1 if float(prev.get("until") or 0) > now_t - max_s * 2.0 else 1
            wait = min(max_s, base_s * (2 ** min(10, n - 1)))
            rec = {"until": int(now_t + wait), "n": n, "why": str(why or "")[:120], "at": int(now_t)}
            doc[str(pilot)] = rec
            write_json(path, doc)
            return rec
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def _backoff_clear(data, pilot):
    """Close a pilot's back-off once it reached and serves its station."""
    path = Path(data) / "fleet" / "bursar_backoff.json"
    if not path.is_file():
        return
    with open(Path(data) / "fleet" / "bursar_backoff.lock", "a+", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            doc = read_json(path, {})
            if isinstance(doc, dict) and str(pilot) in doc:
                doc.pop(str(pilot), None)
                write_json(path, doc)
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def _catalog_base_values(data):
    """{item: catalog base_value} from read.db `items` (process-wide cache, 15 min)."""
    import worldcache as _wc

    def _load():
        out = {}
        db = Path(data) / "store" / "read.db"
        if not db.is_file():
            return out
        con = None
        try:
            con = _wc.ro_db(db, timeout=2.0)
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='items'").fetchone():
                for iid, bv in con.execute("SELECT id, base_value FROM items WHERE base_value > 0"):
                    if iid:
                        out[str(iid)] = int(bv or 0)
        except sqlite3.Error:
            pass
        finally:
            if con is not None:
                con.close()
        return out
    return _wc.cached(("bursar_base_values", str(data)), 900.0, _load)


def _collapsed_floor(iid, fair_p, base_values, sell_cfg=None):
    """Sell floor when the guard's fair value collapsed under penny bids: ratio x catalog base value, else 0.

    Bursar-local stand-in for the market_guard collapsed-fair rule: fair < collapsed_fair_max (10) while the
    catalog base value >= collapsed_catalog_min (50) means every external bid is a 2-3 cr scavenger bid, and
    safe_sell_floor would let the desk list at 2 cr or dump into a 5 cr bid."""
    cfg = sell_cfg if isinstance(sell_cfg, dict) else {}
    bv = int((base_values or {}).get(str(iid)) or 0)
    f_max = float(cfg.get("collapsed_fair_max") if cfg.get("collapsed_fair_max") is not None else 10.0)
    c_min = int(cfg.get("collapsed_catalog_min") if cfg.get("collapsed_catalog_min") is not None else 50)
    ratio = float(cfg.get("collapsed_floor_catalog_ratio") if cfg.get("collapsed_floor_catalog_ratio") is not None else 0.5)
    if bv <= 0 or bv < c_min or ratio <= 0.0 or float(fair_p or 0.0) >= f_max:
        return 0
    return max(2, int(round(bv * ratio)))


def _stock_values(data):
    """({pilot: {base: cr}}, {base: cr}): sellable personal storage per pilot and station, faction storage per base.

    Valued at the guard's fair value, floored at the collapsed-reference value; protected and reserved items and
    bunker fuel left out. Shared across runner threads through worldcache (one read per store write)."""
    import worldcache as _wc

    def _load():
        own, fac = {}, {}
        db = Path(data) / "store" / "read.db"
        if not db.is_file():
            return own, fac
        try:
            _, reserved, vals = load_needs_and_reserves(REPO, data)
        except Exception:
            reserved, vals = set(PROTECTED_ITEMS), {}
        bvals = _catalog_base_values(data)

        def _v(iid):
            fp = float((vals or {}).get(iid) or 0.0)
            return max(fp, float(_collapsed_floor(iid, fp, bvals)))
        con = None
        try:
            con = _wc.ro_db(db, timeout=3.0)
            tbls = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "holdings" in tbls:
                for p_nm, place, iid, units in con.execute(
                        "SELECT pilot, place, item, units FROM holdings WHERE place <> 'hold' AND units > 0 AND COALESCE(pilot, '') NOT IN ('', 'Faction')"):
                    iid = str(iid or "")
                    if not iid or iid in PROTECTED_ITEMS or iid in reserved:
                        continue
                    pm = own.setdefault(str(p_nm), {})
                    pm[str(place)] = pm.get(str(place), 0.0) + _v(iid) * int(units or 0)
            if "faction_storage" in tbls:
                for b_id, iid, units in con.execute("SELECT base, item, units FROM faction_storage WHERE units > 0 AND item <> 'fuel'"):
                    iid = str(iid or "")
                    if not iid or iid in PROTECTED_ITEMS or iid in reserved:
                        continue
                    fac[str(b_id)] = fac.get(str(b_id), 0.0) + _v(iid) * int(units or 0)
        except sqlite3.Error:
            pass
        finally:
            if con is not None:
                con.close()
        return own, fac
    # Served stale while one thread reloads it: inside the full worker a reload took 126 s (2026-12-02), and every desk
    # waited behind it at each new copy of the store.
    return _wc.cached(("bursar_stock_values", str(data), _wc.db_sig(data)), 60.0, _load,
                      stale_s=_wc.STALE_S, family=("bursar_stock_values", str(data)))


def _desk_work_here(data, pilot, base_id, policy, station=None):
    """Why a desk docked at base_id keeps it ('' = no work): our open orders there, its own sellable stock
    there, or a market-making role (mm_spread on and a book of mm_role_min_book_items items or more)."""
    if not pilot or not base_id:
        return ""
    for fn, side in (("bursar_sells.json", "sell"), ("bursar_buys.json", "buy")):
        doc = read_json(Path(data) / "fleet" / fn, {})
        ent = (doc.get("entries") or {}) if isinstance(doc, dict) else {}
        rec = ((ent.get(str(pilot)) or {}).get(str(base_id)) or {}) if isinstance(ent, dict) else {}
        if isinstance(rec, dict) and any(int(v or 0) > 0 for v in (rec.get("items") or {}).values()):
            return "open %s orders" % side
    ten = (policy.get("station_tenure") or {}) if isinstance(policy, dict) else {}
    try:
        own, _fac = _stock_values(data)
    except Exception:
        own = {}
    stock = float(((own or {}).get(str(pilot)) or {}).get(str(base_id)) or 0.0)
    if stock >= float(ten.get("stay_min_stock_cr") if ten.get("stay_min_stock_cr") is not None else 500):
        return "stock %d cr" % int(stock)
    mm = (policy.get("mm_spread") or {}) if isinstance(policy, dict) else {}
    min_items = int(ten.get("mm_role_min_book_items") if ten.get("mm_role_min_book_items") is not None else 5)
    if mm.get("enabled", False) and isinstance(station, dict) and min_items > 0 and int(station.get("items_n") or 0) >= min_items:
        return "market-making role"
    return ""


def compute_startup_unwind_bases(policy, open_needs, station_buy_rows, fleet_others_by_station, owned_station_ids=None):
    """Return station IDs that genuinely require startup unwind without false-triggering on mm_spread/resort/RBW.

    When buy.enabled AND mm_spread.enabled are both active, returns an empty set: mm_spread and
    Ridgecrest hospitality orders are maintained and unwound on-station inside plan_bursar_actions(),
    preventing false-positive cross-station unwind_bases from bypassing max_per_station=1 and stacking
    multiple Bursars onto already-occupied hubs.
    """
    buy_pol = (policy.get("buy") or {}) if isinstance(policy, dict) else {}
    buy_on = bool(buy_pol.get("enabled", True))
    mm_cfg = (policy.get("mm_spread") or {}) if isinstance(policy, dict) else {}
    mm_on = bool(mm_cfg.get("enabled", False))
    if buy_on and mm_on:
        return set()
    if (not buy_on) and (not buy_pol.get("unwind_when_off", True)):
        return set()
    if buy_on and (not buy_pol.get("unwind_excess", True)):
        return set()

    excl0 = set(str(x) for x in (buy_pol.get("exclude_buy_items") or []))
    max_u0 = int(buy_pol.get("max_units_per_order") or 200)
    want0 = {k: v for k, v in (open_needs or {}).items() if k not in excl0} if buy_pol.get("use_needs_tsv", True) else {}
    for extra0 in buy_pol.get("extra_items") or []:
        if isinstance(extra0, str) and extra0 not in want0 and extra0 not in excl0:
            want0[extra0] = max_u0

    rbw_cfg = (policy.get("ridgecrest_public_buy_walls") or {}) if isinstance(policy, dict) else {}
    rbw_on = bool(rbw_cfg.get("enabled", False))
    rbw_items = {str(x) for x in (rbw_cfg.get("items") or []) if x} if rbw_on else set()
    rbw_bases = {str(rbw_cfg.get("base") or "a2cee88abdcb31db229c04315f0ef6e1")} if rbw_on else set()
    if rbw_on and rbw_cfg.get("owned_stations", False) and owned_station_ids:
        rbw_bases |= {str(x) for x in owned_station_ids if x}

    rc_cfg = (policy.get("resort_restock") or {}) if isinstance(policy, dict) else {}
    rc_items = {str(x) for x in (rc_cfg.get("priority_items") or []) if x} if rc_cfg.get("enabled", False) else set()

    unwind = set()
    for st_id, brows in (station_buy_rows or {}).items():
        if not brows:
            continue
        prot = set(rc_items)
        if str(st_id) in rbw_bases:
            prot |= rbw_items
        by_iid = {}
        for o in brows:
            if not isinstance(o, dict):
                continue
            iid = str(o.get("item_id") or "")
            rem = int(o.get("remaining") or o.get("quantity") or 0)
            if iid and rem > 0:
                by_iid[iid] = by_iid.get(iid, 0) + rem
        if not by_iid:
            continue
        if not buy_on:
            if any((iid not in prot) and (not (mm_on and iid not in excl0 and iid not in PROTECTED_ITEMS)) for iid in by_iid):
                unwind.add(str(st_id))
        else:
            other0 = (fleet_others_by_station or {}).get(st_id) or {}
            for iid, lq in by_iid.items():
                if iid in prot:
                    continue
                if _is_excess_buy(lq, want0.get(iid, 0), other0.get(iid, 0), max_u0):
                    unwind.add(str(st_id))
                    break
    return unwind


def load_needs_and_reserves(repo_root, data):
    import worldcache as _wc
    ck = ("bursar_needs", str(repo_root), str(data), _wc.db_sig(data), _wc.file_sig(Path(repo_root) / "game" / "reserve.tsv"))
    # Served stale while one thread reloads it (35 s a reload inside the full worker against a lifetime of 25 s).
    return _wc.cached(ck, 25.0, lambda: _load_needs_and_reserves_uncached(repo_root, data),
                      stale_s=_wc.STALE_S, family=("bursar_needs", str(repo_root), str(data)))


def _load_needs_and_reserves_uncached(repo_root, data):
    """Load open needs, hard reserves (keep=all + short needs), and STRICT live galactic market bids (ZERO catalog base_value!)."""
    open_needs, reserved, live_market_vals = {}, set(PROTECTED_ITEMS), {}
    fleet_stock = {}
    db = Path(data) / "store" / "read.db"
    if db.is_file():
        con = None
        try:
            import worldcache as _wc; con = _wc.ro_db(db, timeout=3.0)
            tbls = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')").fetchall()}
            if "holdings" in tbls:
                for iid, u in con.execute("SELECT item, SUM(units) FROM holdings GROUP BY item").fetchall():
                    if iid and u:
                        fleet_stock[str(iid)] = fleet_stock.get(str(iid), 0) + int(u)
            if "faction_storage" in tbls:
                for iid, u in con.execute("SELECT item, SUM(units) FROM faction_storage GROUP BY item").fetchall():
                    if iid and u:
                        fleet_stock[str(iid)] = fleet_stock.get(str(iid), 0) + int(u)
            if "contract_candidates" in tbls:
                for (short_s,) in con.execute("SELECT short_items FROM contract_candidates WHERE short_items IS NOT NULL").fetchall():
                    for part in str(short_s).split(","):
                        m = re.match(r"\s*([a-z0-9_]+)\s+([\d,]+)", part.strip())
                        if m:
                            iid, qty = m.group(1), int(m.group(2).replace(",", ""))
                            if qty > 0:
                                open_needs[iid] = open_needs.get(iid, 0) + qty
            # Quantity-capped surplus rule: only block an open_need item if fleet stock is <= 1.25x need!
            # Prevents e.g. 401u silicon_ore need from freezing 9,500+ surplus units worth millions of cr!
            for iid, nq in open_needs.items():
                if fleet_stock.get(iid, 0) <= int(nq * 1.25) + 50:
                    reserved.add(iid)
            # Manipulation-resistant cross-station VWM + rolling LULD TWAP oracle (NEVER naive MAX(bid)!)
            try:
                import market_guard as _mg
                _fm = _mg.load_fair_price_map(data, db_path=db)
                for _iid, _rec in _fm.items():
                    _fp = float((_rec or {}).get("fair_price") or 0.0)
                    if _fp > 0:
                        live_market_vals[str(_iid)] = _fp
            except Exception:
                pass
            if not live_market_vals and "books" in tbls:
                cutoff = time.time() - 6.0 * 3600.0
                for iid, mb in con.execute("SELECT item, MAX(bid) FROM books WHERE bid > 0 AND bid_qty > 0 AND t >= ? GROUP BY item", (cutoff,)).fetchall():
                    if iid and mb:
                        live_market_vals[str(iid)] = float(mb)
        except sqlite3.Error:
            pass
        finally:
            if con is not None:
                con.close()
    res_tsv = Path(repo_root) / "game" / "reserve.tsv"
    if res_tsv.is_file():
        try:
            for ln in res_tsv.read_text(encoding="ascii", errors="replace").splitlines():
                ln = ln.strip()
                if not ln or ln.startswith("#") or ln.lower().startswith("kind\t"):
                    continue
                cols = ln.split("\t")
                if len(cols) >= 3:
                    rkind, rid, runits = cols[0].strip().lower(), cols[1].strip(), cols[2].strip().lower()
                    if rkind == "keep" and rid:
                        if runits == "all":
                            reserved.add(rid)
                        else:
                            try:
                                need_u = int(float(runits))
                                if fleet_stock.get(rid, 0) <= int(need_u * 1.25):
                                    reserved.add(rid)
                            except ValueError:
                                reserved.add(rid)
        except OSError:
            pass
    return open_needs, reserved, live_market_vals


def _book_escrow(data, pilot, kind, credits):
    """Record double-entry Exchange buy escrow move in data/fleet/onetime.json."""
    amt = int(round(credits or 0))
    if not pilot or amt == 0:
        return
    try:
        gate.book_onetime(str(pilot), "Exchange buy escrow: " + str(kind), amt, data=data)
    except Exception:
        pass


def sync_fleet_buys(data, pilot, base_id, own_orders, ttl_s=21600, now_t=None, skip_fill_oids=None, book_fills=False):
    """Record pilot open buy units at base_id in data/fleet/bursar_buys.json; return {item: qty_by_others}.

    When book_fills=True, detects filled units on tracked non-cancelled buy orders and books
    `Exchange buy escrow: filled` (+filled_cr) so COGS hits in the window goods actually arrive."""
    now_t = time.time() if now_t is None else float(now_t)
    skip_set = set(str(x) for x in (skip_fill_oids or ()))
    fdir = Path(data) / "fleet"
    fdir.mkdir(parents=True, exist_ok=True)
    lock_path = fdir / "bursar_buys.lock"
    ledger_path = fdir / "bursar_buys.json"
    my_items = {}
    my_orders = {}
    for o in own_orders or []:
        if isinstance(o, dict) and str(o.get("side") or o.get("order_type") or "").lower() == "buy":
            rem = int(o.get("remaining") or o.get("quantity") or 0)
            iid = str(o.get("item_id") or "")
            oid = str(o.get("order_id") or o.get("id") or "")
            pr = int(o.get("price_each") or o.get("price") or 0)
            if iid and rem > 0:
                my_items[iid] = my_items.get(iid, 0) + rem
                if oid:
                    my_orders[oid] = {"item": iid, "rem": rem, "price": pr, "first_seen": int(now_t)}
    others = {}
    filled_cr = 0
    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            doc = read_json(ledger_path, {})
            entries = doc.get("entries") if isinstance(doc, dict) and isinstance(doc.get("entries"), dict) else {}
            prev_orders = {}
            if pilot and base_id:
                prev_rec = ((entries.get(str(pilot)) or {}).get(str(base_id)) or {})
                if isinstance(prev_rec.get("orders"), dict):
                    prev_orders = prev_rec["orders"]
            if book_fills and prev_orders:
                for oid, prec in prev_orders.items():
                    if str(oid) in skip_set or not isinstance(prec, dict):
                        continue
                    p_rem = int(prec.get("rem") or 0)
                    p_pr = int(prec.get("price") or 0)
                    c_rem = int((my_orders.get(str(oid)) or {}).get("rem") or 0)
                    if p_rem > c_rem and p_pr > 0:
                        filled_cr += (p_rem - c_rem) * p_pr
            cleaned = {}
            for p_nm, bases in entries.items():
                if not isinstance(bases, dict):
                    continue
                kept_b = {}
                for b_id, rec in bases.items():
                    if isinstance(rec, dict) and (now_t - float(rec.get("at") or 0)) <= ttl_s:
                        im = rec.get("items")
                        if isinstance(im, dict) and im:
                            entry_obj = {"at": int(rec.get("at") or now_t), "items": {str(k): int(v) for k, v in im.items() if int(v or 0) > 0}}
                            if isinstance(rec.get("orders"), dict) and rec["orders"]:
                                entry_obj["orders"] = rec["orders"]
                            kept_b[str(b_id)] = entry_obj
                if kept_b:
                    cleaned[str(p_nm)] = kept_b
            if pilot and base_id:
                p_map = cleaned.setdefault(str(pilot), {})
                if my_items:
                    p_map[str(base_id)] = {"at": int(now_t), "items": my_items, "orders": my_orders}
                else:
                    p_map.pop(str(base_id), None)
                    if not p_map:
                        cleaned.pop(str(pilot), None)
            for p_nm, bases in cleaned.items():
                for b_id, rec in bases.items():
                    if p_nm == str(pilot) and b_id == str(base_id):
                        continue
                    for iid, qty in (rec.get("items") or {}).items():
                        others[iid] = others.get(iid, 0) + int(qty or 0)
            write_json(ledger_path, {"updated_at": int(now_t), "entries": cleaned})
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)
    if book_fills and filled_cr > 0:
        _book_escrow(data, pilot, "filled", filled_cr)
    return others


def sync_fleet_sells(data, pilot, base_id, own_orders, ttl_s=21600, now_t=None):
    """Record pilot open sell-order escrow units at base_id in data/fleet/bursar_sells.json.

    Allows store.py (stock_hour) and accounting.py (balance sheet / accrual P&L) to treat active
    Exchange sell listings as inventory-in-escrow rather than a fake -100% write-off.

    Order life cycle per order id, kept across passes (the stale-step decay of plan_bursar_actions reads it):
      first_seen  the first pass that saw the order (never reset);
      priced_at   the pass that saw its current price (reset when the price changes);
      filled_at   the last pass whose remaining fell (a fill: the price is not stale).
    Earlier versions only carried first_seen and never wrote it, so the decay never ran.
    """
    now_t = time.time() if now_t is None else float(now_t)
    fdir = Path(data) / "fleet"
    fdir.mkdir(parents=True, exist_ok=True)
    lock_path = fdir / "bursar_sells.lock"
    ledger_path = fdir / "bursar_sells.json"
    my_items = {}
    my_orders = {}
    for o in own_orders or []:
        if isinstance(o, dict) and str(o.get("side") or o.get("order_type") or "").lower() == "sell":
            rem = int(o.get("remaining") or o.get("quantity") or 0)
            iid = str(o.get("item_id") or "")
            oid = str(o.get("order_id") or o.get("id") or "")
            pr = int(o.get("price_each") or o.get("price") or 0)
            if iid and rem > 0:
                my_items[iid] = my_items.get(iid, 0) + rem
                if oid:
                    my_orders[oid] = {"item": iid, "rem": rem, "price": pr}
    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            doc = read_json(ledger_path, {})
            entries = doc.get("entries") if isinstance(doc, dict) and isinstance(doc.get("entries"), dict) else {}
            # Previous pass of this pilot at this base, read before the TTL sweep so a desk coming back keeps its history.
            prev_rec = ((entries.get(str(pilot)) or {}).get(str(base_id)) or {}) if (pilot and base_id and isinstance(entries.get(str(pilot)), dict)) else {}
            prev_ords = prev_rec.get("orders") if isinstance(prev_rec, dict) and isinstance(prev_rec.get("orders"), dict) else {}
            cleaned = {}
            for p_nm, bases in entries.items():
                if not isinstance(bases, dict):
                    continue
                kept_b = {}
                for b_id, rec in bases.items():
                    if isinstance(rec, dict) and (now_t - float(rec.get("at") or 0)) <= ttl_s:
                        im = rec.get("items")
                        if isinstance(im, dict) and im:
                            eobj = {"at": int(rec.get("at") or now_t), "items": {str(k): int(v) for k, v in im.items() if int(v or 0) > 0}}
                            if isinstance(rec.get("orders"), dict) and rec["orders"]:
                                eobj["orders"] = rec["orders"]
                            kept_b[str(b_id)] = eobj
                if kept_b:
                    cleaned[str(p_nm)] = kept_b
            if pilot and base_id:
                p_map = cleaned.setdefault(str(pilot), {})
                if my_items:
                    now_i = int(now_t)
                    for _oid, _od in my_orders.items():
                        _po = prev_ords.get(_oid) if isinstance(prev_ords.get(_oid), dict) else {}
                        _fs = int(_po.get("first_seen") or 0)
                        _od["first_seen"] = _fs if _fs > 0 else now_i
                        same_price = bool(_po) and int(_po.get("price") or 0) == int(_od.get("price") or 0)
                        _od["priced_at"] = (int(_po.get("priced_at") or _od["first_seen"]) if same_price else now_i)
                        if _po and int(_po.get("rem") or 0) > int(_od.get("rem") or 0):
                            _od["filled_at"] = now_i
                        elif _po.get("filled_at"):
                            _od["filled_at"] = int(_po["filled_at"])
                    p_map[str(base_id)] = {"at": int(now_t), "items": my_items, "orders": my_orders}
                else:
                    p_map.pop(str(base_id), None)
                    if not p_map:
                        cleaned.pop(str(pilot), None)
            write_json(ledger_path, {"updated_at": int(now_t), "entries": cleaned})
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)
    return my_items


def reserve_fleet_buy(data, pilot, base_id, iid, want_qty, max_fleet_need, ttl_s=21600, now_t=None):
    """Atomically reserve fleet-wide buy quota under bursar_buys.lock (exact 'entries' schema matching sync_fleet_buys)."""
    want_qty = int(want_qty or 0)
    max_fleet_need = int(max_fleet_need or 0)
    if want_qty <= 0 or max_fleet_need <= 0 or not iid:
        return 0
    now_t = time.time() if now_t is None else float(now_t)
    fdir = Path(data) / "fleet"
    fdir.mkdir(parents=True, exist_ok=True)
    lock_path = fdir / "bursar_buys.lock"
    ledger_path = fdir / "bursar_buys.json"
    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            doc = read_json(ledger_path, {})
            entries = doc.get("entries") if isinstance(doc, dict) and isinstance(doc.get("entries"), dict) else {}
            cleaned = {}
            others_q = 0
            for p_nm, bases in entries.items():
                if not isinstance(bases, dict):
                    continue
                kept_b = {}
                for b_id, rec in bases.items():
                    if isinstance(rec, dict) and (now_t - float(rec.get("at") or 0)) <= ttl_s:
                        im = rec.get("items")
                        if isinstance(im, dict) and im:
                            kept_b[str(b_id)] = dict(rec)
                            if not (p_nm == str(pilot) and b_id == str(base_id)):
                                others_q += int(im.get(str(iid)) or 0)
                if kept_b:
                    cleaned[str(p_nm)] = kept_b
            p_map = cleaned.setdefault(str(pilot), {})
            my_rec = dict(p_map.get(str(base_id)) or {"at": int(now_t), "items": {}, "orders": {}})
            my_items = dict(my_rec.get("items") or {})
            my_cur = int(my_items.get(str(iid)) or 0)
            rem_room = max(0, max_fleet_need - others_q - my_cur)
            grant = min(want_qty, rem_room)
            if grant > 0:
                my_items[str(iid)] = my_cur + grant
                my_rec["at"] = int(now_t)
                my_rec["items"] = my_items
                p_map[str(base_id)] = my_rec
                write_json(ledger_path, {"updated_at": int(now_t), "entries": cleaned})
            return grant
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def _is_excess_buy(listed_here, tot_need, other_q, max_units):
    """True when open buy units at one station exceed this pilot's fleet-wide share."""
    listed_here = int(listed_here or 0)
    if listed_here <= 0:
        return False
    tot_need = int(tot_need or 0)
    if tot_need <= 0:
        return True
    other_q = int(other_q or 0)
    allowed_here = max(0, min(tot_need - other_q, int(max_units or 200)))
    return listed_here > max(allowed_here, int(allowed_here * 1.25))



def _bursar_can_withdraw_faction(data, pilot):
    emp = read_json(Path(data) / "empire" / "empire.json", {})
    if not isinstance(emp, dict):
        return False
    allowed = {"leader", "officer"}
    for r in (emp.get("roles") or []):
        if isinstance(r, dict) and (r.get("permissions") or {}).get("manage_treasury"):
            for k in ("id", "name"):
                if r.get(k):
                    allowed.add(str(r[k]).strip().lower())
    for m in (emp.get("members") or []):
        if not isinstance(m, dict):
            continue
        nm = str(m.get("pilot") or m.get("name") or m.get("member") or m.get("username") or "").strip()
        if nm == str(pilot):
            return str(m.get("role") or m.get("rank") or "").strip().lower() in allowed
    return False


def _bursar_active_lockboxes(data):
    emp = read_json(Path(data) / "empire" / "empire.json", {})
    out = set()
    owned_outposts = set()
    if isinstance(emp, dict):
        for b in (emp.get("bases") or []):
            if isinstance(b, dict) and str(b.get("kind") or "").lower() == "outpost":
                bid = str(b.get("base") or b.get("id") or "")
                if bid:
                    owned_outposts.add(bid)
        for f in (emp.get("facilities") or []):
            if not isinstance(f, dict) or str(f.get("status") or "active") != "active":
                continue
            ft = str(f.get("type") or "")
            if ft in ("faction_lockbox", "faction_storage_bay", "faction_warehouse", "company_store", "market_terminal"):
                bid = str(f.get("base") or "")
                if bid and bid not in owned_outposts:
                    out.add(bid)
    # Also include any non-outpost base holding significant faction_storage (>=10k units or active depot stock)
    db_p = Path(data) / "store" / "read.db"
    if db_p.exists():
        try:
            con = _wc.ro_db(db_p, timeout=2.0)
            try:
                for (bid,) in con.execute(
                    "SELECT base FROM faction_storage WHERE units > 0 GROUP BY base HAVING SUM(units) >= 5000"
                ).fetchall():
                    bs = str(bid or "")
                    if bs and bs not in owned_outposts:
                        out.add(bs)
            finally:
                con.close()
        except Exception:
            pass
    return out


def _sync_bursar_receivers(data, claims, now_t=None):
    """Auto-register live docked Bursar Traders into data/fleet/receivers.json['trader'][base_id].

    At active Faction Lockbox hubs, strictly prefer [CLTV] Officer Bursars over outside-faction co-holders
    so non-faction Hunter handoffs go straight to the permanently docked Officer who can push to Lockbox!
    """
    now_t = time.time() if now_t is None else float(now_t)
    rec_p = Path(data) / "fleet" / "receivers.json"
    rec = read_json(rec_p, {})
    if not isinstance(rec, dict):
        rec = {}
    tr = dict(rec.get("trader") or {}) if isinstance(rec.get("trader"), dict) else {}
    active_lbs = _bursar_active_lockboxes(data)
    by_base = {}
    for _k, _v in (claims.items() if isinstance(claims, dict) else []):
        if not isinstance(_v, dict) or (now_t - float(_v.get("claimed_at") or 0)) > 7200.0:
            continue
        b_id = str(_v.get("base") or _k.split("#")[0] or "").strip()
        if not b_id:
            continue
        holders = _v.get("holders") if isinstance(_v.get("holders"), dict) else {}
        cand_ps = [str(hp).strip() for hp, hat in holders.items() if str(hp).strip() and (now_t - float(hat or 0)) <= 7200.0]
        p0 = str(_v.get("pilot") or "").strip()
        if p0 and p0 not in cand_ps:
            cand_ps.append(p0)
        for p_nm in cand_ps:
            by_base.setdefault(b_id, [])
            if p_nm not in by_base[b_id]:
                by_base[b_id].append(p_nm)
    if by_base:
        for b_id, plist in by_base.items():
            chosen_ps = plist
            if b_id in active_lbs:
                off_ps = [p for p in plist if _bursar_can_withdraw_faction(data, p)]
                if off_ps:
                    chosen_ps = off_ps
            tr[b_id] = chosen_ps[0] if len(chosen_ps) == 1 else sorted(chosen_ps)
        rec["trader"] = tr
        write_json(rec_p, rec)


def _central_depot_floors(repo_root, base_id):
    """Return {item_id: min_faction_stock} for central_depot_base so faction_pull never drains strategic reserves."""
    if not base_id:
        return {}
    try:
        hp = json.loads((Path(repo_root) / "game" / "haul-policy.json").read_text())
        if str(hp.get("central_depot_base") or "") == str(base_id):
            return {str(k): int(v) for k, v in (hp.get("central_depot_targets") or {}).items() if int(v or 0) > 0}
    except Exception:
        pass
    return {}


_BURSAR_ITEM_SIZES = {}


def _bursar_item_sizes(data):
    key = str(data or "")
    now_t = time.time()
    rec = _BURSAR_ITEM_SIZES.get(key)
    if rec and (now_t - rec[0]) < 600.0:
        return rec[1]
    out = {}
    try:
        import sqlite3 as _sq_bs
        dbp = Path(data) / "store" / "read.db"
        if dbp.is_file():
            con = _sq_bs.connect("file:%s?mode=ro&immutable=1" % dbp, uri=True, timeout=2.0)
            for iid, sz in con.execute("SELECT id, size FROM items WHERE size > 1").fetchall():
                if iid and int(sz or 1) > 1:
                    out[str(iid)] = int(sz)
            con.close()
    except Exception:
        pass
    _BURSAR_ITEM_SIZES[key] = (now_t, out)
    return out


def _select_faction_surplus_to_pull(fac_items, book, reserved, free_hold, max_kinds=4, catalog_vals=None, depot_floors=None, item_sizes=None):
    """Pure planner: select non-reserved marketable faction lockbox items at this hub to pull for immediate Bursar selling/crafting."""
    if not fac_items or free_hold < 1:
        return []
    import market_guard as _mg_fp
    cands = []
    for iid, q in fac_items.items():
        qty = int(q or 0)
        _df = int((depot_floors or {}).get(iid) or 0)
        if _df > 0:
            qty = max(0, qty - _df)
        if qty <= 0 or iid in PROTECTED_ITEMS or iid in reserved:
            continue
        row = book.get(iid) or {}
        bid = float(row.get("best_buy") or 0)
        bq = int(row.get("best_buy_qty") or row.get("buy_quantity") or 0)
        ask = float(row.get("best_sell") or 0)
        if bid <= 0 and ask <= 0:
            continue
        fv = float((catalog_vals or {}).get(iid) or 0.0)
        if fv >= 25.0:
            sfloor = _mg_fp.safe_sell_floor(iid, bid, ask, fv)
            if not ((bid >= sfloor and (bq >= 1 or "best_buy_qty" not in row)) or ask >= sfloor):
                continue
        uval = bid if bid > 0 else ask * 0.7
        _sz = max(1, int((item_sizes or {}).get(iid, 1)))
        _max_u = min(qty, int(free_hold) // _sz)
        if _max_u < 1:
            continue
        cands.append((uval * _max_u, iid, _max_u, _sz))
    cands.sort(reverse=True)
    picks = []
    rem = int(free_hold)
    for _, iid, tq, _sz in cands[:max_kinds]:
        take = min(tq, rem // _sz)
        if take >= 1:
            picks.append((iid, take))
            rem -= take * _sz
        if rem < 1:
            break
    return picks

def _treasury_credits(data):
    """Read live faction treasury credits from empire.json (or None if unavailable)."""
    emp = read_json(Path(data) / "empire" / "empire.json", {})
    if isinstance(emp, dict):
        for k in ("credits", "treasury"):
            v = emp.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return int(v)
        fac = emp.get("faction")
        if isinstance(fac, dict):
            for k in ("credits", "treasury"):
                v = fac.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    return int(v)
    return None



def _owned_station_ids(data_dir):
    """Return set of all owned player station base IDs from empire.json (auto-scales to all 5 stations)."""
    out = {"a2cee88abdcb31db229c04315f0ef6e1"}
    emp = read_json(Path(data_dir) / "empire" / "empire.json", {})
    if isinstance(emp, dict):
        for b in (emp.get("bases") or []):
            if isinstance(b, dict) and str(b.get("kind") or "").lower() == "station" and b.get("base"):
                out.add(str(b["base"]))
    return out


def _fleet_item_units(data_dir):
    """{item: units} the fleet holds anywhere: every pilot's station storage and holds plus every faction storage
    (read.db holdings without its mirrored `Faction` rows, plus faction_storage). Process-wide cache, 60 s."""
    import worldcache as _wc

    def _load():
        out = {}
        db = Path(data_dir) / "store" / "read.db"
        if not db.is_file():
            return out
        con = None
        try:
            con = _wc.ro_db(db, timeout=3.0)
            tbls = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "holdings" in tbls:
                for iid, u in con.execute("SELECT item, SUM(units) FROM holdings WHERE units > 0 AND COALESCE(pilot, '') <> 'Faction' GROUP BY item"):
                    if iid:
                        out[str(iid)] = out.get(str(iid), 0) + int(u or 0)
            if "faction_storage" in tbls:
                for iid, u in con.execute("SELECT item, SUM(units) FROM faction_storage WHERE units > 0 GROUP BY item"):
                    if iid:
                        out[str(iid)] = out.get(str(iid), 0) + int(u or 0)
        except sqlite3.Error:
            pass
        finally:
            if con is not None:
                con.close()
        return out
    return _wc.cached(("bursar_fleet_item_units", str(data_dir), _wc.db_sig(data_dir)), 60.0, _load)


def _load_resort_shortfalls(data_dir, policy):
    """Return ordered [(item_id, shortfall_units)] for starved Ridgecrest hospitality venue consumables.

    Measured fleet-wide: target - (the resort's faction storage + every unit of that item the fleet holds
    anywhere else). Open buy orders come off in the planner (fleet_open_buys + own). The old measure read the
    resort alone, so each desk bought the same shortfall again into its own storage and it never closed."""
    rc = policy.get("resort_restock") if isinstance(policy, dict) else None
    if not isinstance(rc, dict) or not rc.get("enabled", False):
        return []
    rbase = str(rc.get("base") or "a2cee88abdcb31db229c04315f0ef6e1")
    target = max(1, int(rc.get("target_stock_per_item") or 24))
    pitems = [str(x) for x in (rc.get("priority_items") or []) if x]
    if not pitems:
        return []
    have = {}
    emp = read_json(Path(data_dir) / "empire" / "empire.json", {})
    if isinstance(emp, dict):
        for r in (emp.get("faction_storage") or []):
            if isinstance(r, dict) and str(r.get("base") or "") == rbase and r.get("item"):
                have[str(r["item"])] = max(have.get(str(r["item"]), 0), int(r.get("units") or 0))
    try:
        held = _fleet_item_units(data_dir)
    except Exception:
        held = {}
    out = []
    for iid in pitems:
        # read.db's fleet total already holds the resort's own faction storage; empire.json may be fresher.
        short = target - max(int(have.get(iid) or 0), int((held or {}).get(iid) or 0))
        if short > 0:
            out.append((iid, short))
    return out


def _restock_buy_bases(data_dir, policy):
    """Stations where the resort restock may buy: the resort, and bases with an active faction lockbox,
    storage bay or warehouse (hauler pickup), outposts left out."""
    rc = (policy.get("resort_restock") or {}) if isinstance(policy, dict) else {}
    out = {str(rc.get("base") or "a2cee88abdcb31db229c04315f0ef6e1")}
    emp = read_json(Path(data_dir) / "empire" / "empire.json", {})
    if isinstance(emp, dict):
        outposts = {str(b.get("base") or b.get("id") or "") for b in (emp.get("bases") or []) if isinstance(b, dict) and str(b.get("kind") or "").lower() == "outpost"}
        for f in (emp.get("facilities") or []):
            if isinstance(f, dict) and str(f.get("status") or "active") == "active" and str(f.get("type") or "") in ("faction_lockbox", "faction_storage_bay", "faction_warehouse"):
                b_id = str(f.get("base") or "")
                if b_id and b_id not in outposts:
                    out.add(b_id)
    return out


def _restock_reserve(data_dir, pilot, base_id, iid, qty, cap_units, window_h=24.0, now_t=None):
    """Atomically grant up to `qty` units of a resort restock buy under a fleet-wide per-item cap.

    Counts the item's successful buys in resort_restock.jsonl over window_h plus reservations of the last
    10 minutes, under an exclusive lock on the file, and appends a reservation row (ok false, spend 0) for
    the granted units so two desks never buy the same shortfall in the same minute."""
    qty = int(qty or 0)
    cap_units = int(cap_units or 0)
    if qty <= 0 or cap_units <= 0 or not iid:
        return 0
    now_t = time.time() if now_t is None else float(now_t)
    path = Path(data_dir) / "fleet" / "resort_restock.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            fh.seek(0)
            used = 0
            cut = now_t - float(window_h or 24.0) * 3600.0
            for ln in fh.read().splitlines():
                if str(iid) not in ln:
                    continue
                try:
                    rec = json.loads(ln)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or str(rec.get("item") or "") != str(iid):
                    continue
                t_r = float(rec.get("t") or 0)
                if rec.get("ok") and t_r >= cut:
                    used += int(rec.get("qty") or 0)
                elif rec.get("reserve") and t_r >= now_t - 600.0:
                    used += int(rec.get("qty") or 0)
            grant = max(0, min(qty, cap_units - used))
            if grant > 0:
                fh.seek(0, 2)
                fh.write(json.dumps({"t": int(now_t), "pilot": str(pilot), "base": str(base_id), "item": str(iid), "qty": int(grant),
                                     "unit_cr": 0, "spend_cr": 0, "ok": False, "reserve": True}, separators=(",", ":")) + "\n")
                fh.flush()
            return grant
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


# The station's service goods (market, workshop, shield, refueling dock) the consolidation lane always moves.
CONSOLIDATE_SERVICE_GOODS = ("trade_authenticator", "focused_crystal", "power_cell", "coolant_fluid", "steel_plate", "circuit_board")


def _consolidate_items(repo_root, cfg):
    """Goods the consolidation lane moves into faction storage: consolidate_to_faction.items when given, else the
    resort's menu goods and their inputs (game/haul-policy.json hub_upkeep_venue_goods; without it every good of
    hub_upkeep_targets.station) plus CONSOLIDATE_SERVICE_GOODS."""
    if isinstance(cfg, dict) and isinstance(cfg.get("items"), list) and cfg.get("items"):
        return {str(x) for x in cfg["items"] if x}
    out = set(CONSOLIDATE_SERVICE_GOODS)
    hp = read_json(Path(repo_root) / "game" / "haul-policy.json", {})
    vg = hp.get("hub_upkeep_venue_goods") if isinstance(hp, dict) and isinstance(hp.get("hub_upkeep_venue_goods"), dict) else {}
    for v in vg.values():
        if isinstance(v, dict):
            out.update(str(x) for x in (v.get("menu") or {}))
            out.update(str(x) for x in (v.get("inputs") or ()))
    if not vg:
        tg = ((hp.get("hub_upkeep_targets") or {}).get("station") or {}) if isinstance(hp, dict) else {}
        out.update(str(k) for k, v in tg.items() if isinstance(v, (int, float)) and int(v) > 0)
    return out


def _consolidate_bases(data_dir, policy):
    """Stations where a desk may put goods into faction storage the haulers draw on: our own stations, and bases with
    an active faction lockbox, storage bay or warehouse (outposts left out, as _restock_buy_bases does)."""
    return _owned_station_ids(data_dir) | _restock_buy_bases(data_dir, policy)


def plan_faction_consolidation(stored, own_orders, items, cfg, values=None, room=None):
    """Pure planner: [(item, units)] to move from the desk's personal storage into faction storage here.

    Never an item the desk has a live sell order for here; at most max_kinds_per_pass kinds and max_units_per_pass
    units, every lot at least min_lot; the station's service goods first, then the most valuable holding. `room`
    ({item: units}) caps an item at what the station still takes (own station: target minus faction stock); an item
    absent from `room` is not capped."""
    cfg = cfg if isinstance(cfg, dict) else {}
    svc = {str(x) for x in (cfg.get("service_goods") or CONSOLIDATE_SERVICE_GOODS)}
    max_k = max(0, int(cfg["max_kinds_per_pass"])) if cfg.get("max_kinds_per_pass") is not None else 4
    max_u = max(0, int(cfg["max_units_per_pass"])) if cfg.get("max_units_per_pass") is not None else 400
    min_lot = max(1, int(cfg.get("min_lot") or 5))
    listed = set()
    for o in own_orders or []:
        if isinstance(o, dict) and str(o.get("side") or o.get("order_type") or "").lower() == "sell" and int(o.get("remaining") or 0) > 0:
            listed.add(str(o.get("item_id") or ""))
    cands = []
    for iid, q in (stored or {}).items():
        iid, q = str(iid), int(q or 0)
        if room is not None and iid in room:
            q = min(q, max(0, int(room[iid] or 0)))
        if iid not in items or iid in listed or iid in PROTECTED_ITEMS or q < min_lot:
            continue
        cands.append((iid not in svc, -q * float((values or {}).get(iid) or 0.0), iid, q))
    cands.sort()
    picks, left = [], max_u
    for _s, _v, iid, q in cands:
        if len(picks) >= max_k or left < min_lot:
            break
        take = min(q, left)
        picks.append((iid, take))
        left -= take
    return picks


def consolidate_to_faction(data_dir, repo_root, pilot, base_id, stored, own_orders, policy, raw, values=None, notes=None, say=None, pause=TICK):
    """Lane: a desk docked where our faction keeps storage moves the resort's goods it holds HERE out of its personal
    storage into faction storage (spacemolt_storage deposit, source=storage, target=faction), where the haulers'
    transfer jobs see them (_pick_hub_upkeep draws on faction storage only). At our own station the move stops at the
    station's target. One note per deposit; `stored` is decremented in place. Returns the units moved."""
    cfg = (policy.get("consolidate_to_faction") or {}) if isinstance(policy, dict) else {}
    if not isinstance(cfg, dict) or not cfg.get("enabled", False) or not stored:
        return 0
    if str(base_id) not in _consolidate_bases(data_dir, policy):
        return 0
    items = _consolidate_items(repo_root, cfg)
    room = None
    if str(base_id) in _owned_station_ids(data_dir):
        hp = read_json(Path(repo_root) / "game" / "haul-policy.json", {})
        tg = ((hp.get("hub_upkeep_targets") or {}).get("station") or {}) if isinstance(hp, dict) else {}
        fac_here = {}
        emp = read_json(Path(data_dir) / "empire" / "empire.json", {})
        for r in ((emp.get("faction_storage") or []) if isinstance(emp, dict) else []):
            if isinstance(r, dict) and str(r.get("base") or "") == str(base_id) and r.get("item"):
                fac_here[str(r["item"])] = max(fac_here.get(str(r["item"]), 0), int(r.get("units") or 0))
        room = {str(k): max(0, int(v) - fac_here.get(str(k), 0)) for k, v in tg.items() if isinstance(v, (int, float)) and int(v) > 0}
    moved = 0
    for iid, qty in plan_faction_consolidation(stored, own_orders, items, cfg, values=values, room=room):
        d = raw("deposit", {"item_id": iid, "quantity": int(qty), "source": "storage", "target": "faction"}, group="spacemolt_storage")
        if pause:
            time.sleep(pause)
        if not isinstance(d, dict) or "error" in d:
            err = str(d.get("error") if isinstance(d, dict) else d)[:60]
            if notes is not None:
                notes.append("consolidate err %s: %s" % (iid, err))
            if say:
                say("consolidate ERR %d %s @ %s: %s" % (int(qty), iid, base_id, err))
            break
        stored[iid] = max(0, int(stored.get(iid) or 0) - int(qty))
        moved += int(qty)
        if notes is not None:
            notes.append("consolidate %d %s -> faction @ %s" % (int(qty), iid, base_id))
        if say:
            say("consolidate %d %s self -> faction @ %s" % (int(qty), iid, base_id))
    return moved


# The fuel trickle: the feedstock a lockbox base keeps for it (never pulled out of faction storage for sale).
FUEL_TRICKLE_KEEP = ("crystallized_biogas",)
_FUEL_TRICKLE_NEXT = {}     # pilot -> the time before which its desk does not ask the workshop again


def fuel_feedstock_kept(policy):
    """Goods a desk at a lockbox base never sells while the trickle is on, neither pulled out of faction storage nor
    listed from its own storage: the feedstock of our own fuel cells (craft.fuel_trickle_keep; one unit of
    crystallized biogas is two cells, which we otherwise buy)."""
    cfg = (policy.get("craft") or {}) if isinstance(policy, dict) else {}
    if not isinstance(cfg, dict) or not cfg.get("enabled", False):
        return set()
    keep = cfg.get("fuel_trickle_keep")
    return {str(x) for x in (keep if isinstance(keep, list) else FUEL_TRICKLE_KEEP) if x}


def plan_fuel_trickle(stock, fac, base_id, cell_target):
    """Pure planner of the trickle: (recipe id, runs, output item, output units per run) or None.

    `stock` is the store the inputs come from (the desk's own storage here, or the faction's), `fac` the faction's
    store here, which holds the meters: fuel recipes only while it has fewer fuel cells than cell_target; at the
    central depot (Node Beta) repair parts while it is short of them."""
    have = lambda k: int((stock or {}).get(k) or 0)
    at = lambda k: int((fac or {}).get(k) or 0)
    if at("fuel_cell") < int(cell_target):
        if have("crystallized_biogas") >= 2:
            return ("biogas_fuel_synthesis", min(20, have("crystallized_biogas")), "fuel_cell", 2)
        if have("plasma_gas") >= 6 and have("hydrogen_gas") >= 6:
            return ("crack_plasma_fuel_cells", min(20, have("plasma_gas") // 3, have("hydrogen_gas") // 3), "fuel_cell", 2)
        if have("liquid_hydrogen") >= 6 and have("steel_plate") >= 3:
            return ("craft_fuel_cell", min(20, have("liquid_hydrogen") // 2, have("steel_plate")), "fuel_cell", 1)
        if have("hydrogen_gas") >= 24 and have("steel_plate") >= 3 and have("liquid_hydrogen") < 30:
            return ("compress_hydrogen_gas", min(10, have("hydrogen_gas") // 8), "liquid_hydrogen", 3)
    if str(base_id) == "node_beta_industrial_station":
        if at("circuit_board") < 400 and have("copper_ore") >= 6 and have("silicon_ore") >= 4 and have("energy_crystal") >= 2:
            return ("fabricate_circuit_boards", min(10, have("copper_ore") // 3, have("silicon_ore") // 2, have("energy_crystal")), "circuit_board", 2)
        if at("steel_plate") < 2000 and have("iron_ore") >= 25:
            return ("refine_steel", min(20, have("iron_ore") // 5), "steel_plate", 2)
    return None


def fuel_trickle(raw, body, base_id, stored, policy, say=None, pause=TICK, fleet_fc=0):
    """Lane: a desk docked at a lockbox base cracks our own gas there into fuel cells for the haulers' bunker and
    upkeep jobs. ONE craft command does it: the inputs come from the desk's own storage here (source=storage) or,
    without any there, from faction storage (source=faction), and the cells are laid into faction storage
    (deliver_to=faction), where the haulers' transfer jobs draw. Nothing is withdrawn first: from 2026-11-26 the
    lane withdrew the inputs into the hold and then asked for a craft from station storage, which the game refused
    without a line in any log, and the desk listed the gas in its hold for sale (20 units of biogas a poll at about
    60 cr, while the fleet bought the two cells each makes at 100 cr apiece). The caller's gate is the desk's right
    to spend faction stock (_bursar_can_withdraw_faction). Returns (units ordered, seconds to wait before asking
    again): the time the job takes after an order, craft.fuel_trickle_retry_s after a refusal."""
    cfg = (policy.get("craft") or {}) if isinstance(policy, dict) else {}
    retry = float(cfg["fuel_trickle_retry_s"]) if cfg.get("fuel_trickle_retry_s") is not None else 600.0
    target = int(cfg["fuel_trickle_base_target"]) if cfg.get("fuel_trickle_base_target") is not None else 2000
    fd = body(raw("view", {"station_id": base_id, "target": "faction"}, group="spacemolt_storage"))
    fac = {}
    for r in (fd.get("items") or fd.get("storage") or []):
        if isinstance(r, dict) and r.get("item_id"):
            fac[str(r["item_id"])] = fac.get(str(r["item_id"]), 0) + int(r.get("quantity") or 0)
    plan, src = None, None
    for name, stock in (("storage", stored or {}), ("faction", fac)):
        plan = plan_fuel_trickle(stock, fac, base_id, target)
        if plan:
            src = name
            break
    if not plan:
        return 0, 120.0
    rid, runs, out_item, per = plan
    req = {"recipe_id": rid, "quantity": int(runs) * int(per), "source": src, "deliver_to": "faction"}
    quote = raw("craft", dict(req, dry_run=True), group="spacemolt")
    det = body(quote)
    det = det.get("details") if isinstance(det.get("details"), dict) else det
    err = str(quote.get("error") or "") if isinstance(quote, dict) else "no answer"
    if err or det.get("have_inputs", True) is False or det.get("have_credits", True) is False:
        if say:
            say("bursar_fuel_trickle skip %s (%s -> faction @ %s): %s" % (rid, src, base_id, (err or str(det.get("message") or "the quote lacks inputs or credits"))[:120]))
        return 0, retry
    done = raw("craft", req, group="spacemolt")
    if pause:
        time.sleep(pause)
    if not isinstance(done, dict) or done.get("error"):
        if say:
            say("bursar_fuel_trickle ERR %s (%s -> faction @ %s): %s" % (rid, src, base_id, str(done.get("error") if isinstance(done, dict) else done)[:120]))
        return 0, retry
    if say:
        say("bursar_fuel_trickle %dx %s (%s, %s -> faction @ %s, fleet_fc=%d)" % (int(runs) * int(per), out_item, rid, src, base_id, int(fleet_fc or 0)))
    try:
        per_run_ticks = float(det.get("effective_time_per_run") or 0.5)
    except (TypeError, ValueError):
        per_run_ticks = 0.5
    return int(runs) * int(per), max(30.0, int(runs) * per_run_ticks * 10.0 + 10.0)


CRIT_INFRA_UPKEEP = frozenset(("flex_polymer", "copper_wiring", "steel_plate", "power_cell", "coolant_fluid", "focused_crystal", "trade_authenticator", "catalytic_scrubber_cartridge"))


def _eval_mm_spread_item(iid, row, frec, stored_items, own_sell, own_buy, same_station_cltv_buys, mm_cfg, excl_mm):
    """Evaluate a single item for guarded 2-sided passive market-making (mm_spread).

    Implements:
      - market_guard v2 qualification (spoof_risk == LOW, stations >= min_stations, fair >= min_fair_price)
      - Spoof-ask rejection (ask > fair * max_ask_fair_mult) & producer-glut rejection (ask_qty > max_ask_qty)
      - Falling-knife adverse-selection pull (ask < fair * toxicity_ask_floor_ratio)
      - Avellaneda-Stoikov linear inventory skew + hard Q_max / max_item_value_cr quote pull
      - Hard bid ceiling strictly below Sell Planner floor (no wash-trade / loss churn, no self-crossing)
    Returns (ok, target_price, bid_cap, qty_room, fair_p, ask, stns, score).
    """
    _no = (False, 0, 0, 0, 0.0, 0.0, 0, (0, 0, 0.0))
    if not iid or iid in excl_mm or not isinstance(row, dict) or not isinstance(frec, dict):
        return _no
    if str(frec.get("spoof_risk") or "") != "LOW":
        return _no
    min_stns = max(2, int(mm_cfg.get("min_stations") or 3))
    stns = int(frec.get("stations") or 0)
    if stns < min_stns:
        return _no
    fair_p = float(frec.get("fair_price") or 0.0)
    min_fair = float(mm_cfg.get("min_fair_price") or 15.0)
    if fair_p < min_fair:
        return _no
    ask = float(row.get("best_sell") or 0.0)
    ask_q = int(row.get("best_sell_qty") or row.get("sell_quantity") or 0)
    bid = float(row.get("best_buy") or 0.0)
    min_ask_q = max(1, int(mm_cfg.get("min_ask_qty") or 5))
    max_ask_q = int(mm_cfg.get("max_ask_qty") or 5000)
    if ask <= 0.0 or ask_q < min_ask_q or (max_ask_q > 0 and ask_q > max_ask_q):
        return _no
    max_ask_mult = float(mm_cfg.get("max_ask_fair_mult") or 2.0)
    tox_ratio = float(mm_cfg.get("toxicity_ask_floor_ratio") or 0.80)
    if ask > fair_p * max_ask_mult or ask < fair_p * tox_ratio:
        return _no

    # Avellaneda-Stoikov inventory skew + hard Q_max / value cap
    max_inv = max(1, int(mm_cfg.get("max_inv_per_item") or 25))
    max_val = float(mm_cfg.get("max_item_value_cr") or 4000.0)
    skew_max = min(0.50, max(0.0, float(mm_cfg.get("inv_skew_max_pct") or 0.25)))
    inv_q = int((stored_items or {}).get(iid) or 0) + sum(int(o.get("remaining") or 0) for o in (own_sell.get(iid) or []))
    qty_room_u = max(0, max_inv - inv_q)
    val_room_u = max(0, int((max_val - inv_q * fair_p) // max(1.0, fair_p))) if max_val > 0 else qty_room_u
    qty_room = min(qty_room_u, val_room_u)
    if qty_room <= 0:
        return _no
    inv_frac = min(1.0, max(inv_q / float(max_inv), (inv_q * fair_p) / max(1.0, max_val)))
    inv_factor = max(0.50, 1.0 - skew_max * inv_frac)

    # Hard bid ceiling (strictly below Sell Planner floor and own open asks)
    max_bf = float(mm_cfg.get("max_bid_fair_ratio") or 0.60)
    max_ba = float(mm_cfg.get("max_bid_ask_ratio") or 0.60)
    raw_cap = min(fair_p * max_bf, ask * max_ba) * inv_factor
    my_sells = own_sell.get(iid) or []
    my_min_sell = min((int(o.get("price_each") or 0) for o in my_sells if int(o.get("price_each") or 0) > 0), default=0)
    if my_min_sell > 0:
        raw_cap = min(raw_cap, my_min_sell * 0.70)
    bid_cap = int(raw_cap)
    if ask > 1 and bid_cap >= int(ask):
        bid_cap = int(ask) - 1
    if bid_cap < 10:
        return _no

    mine = own_buy.get(iid) or []
    if not mine and same_station_cltv_buys and iid in same_station_cltv_buys:
        return _no
    outbid = max(1, int(mm_cfg.get("outbid_cr") or 1))
    gap_ratio = float(mm_cfg.get("gap_fill_ratio") or 0.45)
    min_spread = float(mm_cfg.get("min_spread_pct") or 0.40)
    try:
        import market_guard as _mg_mm
        if frec.get("liquidity_tier"):
            min_spread = max(min_spread, _mg_mm.glosten_milgrom_spread_floor(frec))
    except Exception:
        pass

    if mine:
        my_max_buy = max((int(o.get("price_each") or 0) for o in mine if int(o.get("price_each") or 0) > 0), default=0)
        if my_max_buy >= int(bid):
            target = my_max_buy if my_max_buy <= bid_cap else bid_cap
        else:
            if int(bid) + outbid <= bid_cap:
                target = int(bid) + outbid
            else:
                return _no
    else:
        if int(bid) >= bid_cap:
            return _no
        if bid >= fair_p * 0.25:
            target = min(bid_cap, int(bid) + outbid)
        else:
            target = min(bid_cap, max(int(bid) + outbid, int(min(fair_p, ask) * gap_ratio * inv_factor)))

    if target < 10 or (ask - target) / float(target) < min_spread:
        return _no
    max_units = max(1, int(mm_cfg.get("max_units_per_order") or 20))
    val_units = int(max_val // target) if max_val > 0 else max_units
    if not mine and val_units <= 0:
        return _no
    eff_u = min(max_units, qty_room, max(1, val_units))
    score = (1 if stns >= 5 else 0, stns, round((ask - target) * eff_u, 2))
    return (True, int(target), int(bid_cap), int(qty_room), fair_p, ask, stns, score)


def plan_bursar_actions(book, stored_items, own_orders, open_needs, reserved, live_market_vals, credits, policy, fleet_open_buys=None, order_first_seen=None, now_t=None, same_station_cltv_buys=None, fair_price_map=None, treasury_cr=None, resort_shortfalls=None, base_id="", owned_station_ids=None, order_meta=None, catalog_base_values=None, restock_buy_bases=None):
    """Pure planner: the actions one docked desk takes this pass (writes nothing, calls nothing).

    stored_items are the units in station storage; units escrowed by our own sell orders are NOT in storage
    (the game moves them out at listing), so every item with a listing is planned even when storage is 0,
    and all stored units are unlisted units. order_meta {order_id: {first_seen, priced_at, filled_at}} comes
    from bursar_sells.json and drives the stale-step decay; catalog_base_values feeds the collapsed-fair
    floor; restock_buy_bases are the stations where the resort restock may buy (lockbox hubs).
    """
    actions = []
    sell_cfg = policy.get("sell") or {}
    buy_cfg = policy.get("buy") or {}
    min_keep = int(policy.get("min_cash_keep") or 20000)

    own_sell, own_buy = {}, {}
    for o in own_orders or []:
        if not isinstance(o, dict) or int(o.get("remaining") or 0) <= 0:
            continue
        iid = str(o.get("item_id") or "")
        side = str(o.get("side") or o.get("order_type") or "").lower()
        if side == "sell":
            own_sell.setdefault(iid, []).append(o)
        elif side == "buy":
            own_buy.setdefault(iid, []).append(o)

    if sell_cfg.get("enabled", True):
        respect_res = bool(sell_cfg.get("respect_reserve", True))
        max_sell_ords = int(sell_cfg.get("max_orders_per_station") or 8)
        undercut = max(1, int(sell_cfg.get("undercut_cr") or 1))
        min_ratio = float(sell_cfg.get("min_price_ratio") or 0.75)
        hit_ratio = float(sell_cfg.get("instant_hit_bid_ratio") or 0.85)
        _stale_m = float(sell_cfg.get("stale_step_minutes") if sell_cfg.get("stale_step_minutes") is not None else 45.0)
        _stale_pct = min(0.5, max(0.0, float(sell_cfg.get("stale_step_pct") if sell_cfg.get("stale_step_pct") is not None else 0.04)))
        _stale_jit = min(0.9, max(0.0, float(sell_cfg.get("stale_step_jitter") if sell_cfg.get("stale_step_jitter") is not None else 0.2)))
        _rp_mult = float(sell_cfg.get("reprice_above_fair_mult") or 0.0)
        _max_sf_mult = float(sell_cfg.get("max_sell_fair_mult") or 0.0)
        _now = time.time() if now_t is None else float(now_t)
        _rc_sell = policy.get("resort_restock") if isinstance(policy.get("resort_restock"), dict) else {}
        reserved_s = set(reserved or ())
        if _rc_sell.get("enabled", False):
            # Goods bought for the resort are held for it, not resold by the desk that bought them.
            reserved_s |= {str(x) for x in (_rc_sell.get("priority_items") or []) if x}
        used_sell_ords = 0
        import market_guard as _mg_s
        # The game escrows listed units OUT of storage (docs: Markets & Orders); storage_holds_listed=true restores
        # the old reading (stored units include our listings) should a server version ever change that.
        _hold_listed = bool(sell_cfg.get("storage_holds_listed", False))
        # Iterate stored items AND items we only have listings for: a fully listed item has 0 in storage and was
        # skipped before, so its listings were never repriced again.
        sell_iids = {str(k) for k, v in (stored_items or {}).items() if int(v or 0) > 0}
        if bool(sell_cfg.get("manage_listed", True)):                 # staging switch: false = old reach
            sell_iids |= {k for k, v in own_sell.items() if k and v}
        for iid in sorted(sell_iids):
            mine = own_sell.get(iid) or []
            listed = sum(int(o.get("remaining") or 0) for o in mine)
            stored_q = int((stored_items or {}).get(iid) or 0)
            qty = max(0, stored_q - listed) if _hold_listed else stored_q     # unlisted units
            if (qty <= 0 and listed <= 0) or iid in PROTECTED_ITEMS or (respect_res and iid in reserved_s):
                continue
            my_min_sell = min((int(o.get("price_each") or 0) for o in mine if int(o.get("price_each") or 0) > 0), default=0)
            row = (book or {}).get(iid) or {}
            bid = float(row.get("best_buy") or 0)
            bid_q = int(row.get("best_buy_qty") or row.get("buy_quantity") or 0)
            book_ask = float(row.get("best_sell") or 0)
            # Our own quote is not market evidence: when the best ask is ours, the external ask is unknown (0).
            ask_is_ours = bool(mine) and book_ask > 0 and my_min_sell > 0 and int(book_ask) >= my_min_sell
            ask = 0.0 if ask_is_ours else book_ask
            _ask_q = 0 if ask_is_ours else int(row.get("best_sell_qty") or row.get("sell_quantity") or 0)
            # 100% STRICT live-market valuation: live_market_vals holds the guard's fair values.
            gal_bid = float((live_market_vals or {}).get(iid) or 0)
            if bid > 0 and ask > 0:
                ref_p = min(ask, max(bid, ask * 0.70))
            elif bid > 0:
                ref_p = bid
            elif ask > 0:
                ref_p = ask
            elif gal_bid > 0:
                ref_p = gal_bid
            else:
                continue                                          # no external evidence: never walk our price down against itself
            _frec = (fair_price_map or {}).get(iid)
            _oracle_fv = float(_frec.get("fair_price") if isinstance(_frec, dict) else (_frec or 0.0))
            _oracle_twap = float((_frec.get("twap") or 0.0) if isinstance(_frec, dict) else 0.0)
            _risk = str(_frec.get("spoof_risk") or "") if isinstance(_frec, dict) else ""
            _cf = _collapsed_floor(iid, max(_oracle_fv, gal_bid), catalog_base_values, sell_cfg)
            _is_decoy_ask = (ask > 0 and _ask_q in (1, 2) and gal_bid > 0 and ask < gal_bid * 0.35)
            _tight_local_book = (ask > 0 and not _is_decoy_ask and bid >= ask * hit_ratio)
            _twap_proves_higher = (_oracle_twap >= max(25.0, bid * 2.5))
            # Institutional TCA anti-dump anchor: when no real tight local ask exists (ask<=0, 1-2u decoy, wide
            # scavenger spread) OR verified oracle TWAP proves >=2.5x value (e.g. crystal_melt 54 vs 2009/4102),
            # anchor floor to BOTH oracle fair value and 65% of gal_bid. When a real tight two-sided local book
            # clears smoothly (e.g. bid=110/ask=145), respect local reality instead of listing above local ask!
            _use_gal_anchor = (not _tight_local_book) or _twap_proves_higher
            _base_fv = _oracle_fv if _oracle_fv > 0.0 else (gal_bid if (ask <= 0 or _is_decoy_ask) else 0.0)
            _gal_anchor = (gal_bid * 0.65) if (_use_gal_anchor and gal_bid >= 25.0) else 0.0
            _decoy_fv = max(_base_fv, _gal_anchor)
            floor_p = _mg_s.safe_sell_floor(iid, bid, ask, _decoy_fv, min_ratio=min_ratio, fair_floor_ratio=0.72, catalog_value=float((catalog_base_values or {}).get(str(iid)) or 0.0)) if _decoy_fv >= 10.0 else max(2, int(round(ref_p * min_ratio)))
            # Zero-fuel glut clearing: ONLY dump >= 500 units into 1-cr bids if fair AND galactic value are ALSO low (< 8 cr)!
            _glut_fv = max(_oracle_fv, gal_bid)
            if _cf <= 0 and qty >= 500 and _glut_fv < 8.0 and bid_q > 0 and bid >= 1 and (ask <= 0 or bid >= max(1, int(round(ask * hit_ratio)))):
                actions.append(("sell_bid", iid, min(qty, bid_q), int(bid)))
                continue
            if ref_p < 2 and floor_p < 2 and _cf <= 0:
                continue
            if floor_p < 2:
                floor_p = max(2, int(round(ref_p * min_ratio)))
            if _cf > 0:
                floor_p = max(floor_p, _cf)                      # collapsed fair: never under ratio x catalog value
            # Anti-lowball instant-sell guard: block scavenger dumps below safe_sell_floor or <45% of gal_bid!
            _gal_hard = int(round(gal_bid * 0.45)) if (_use_gal_anchor and gal_bid >= 25.0) else 5
            _hard_floor = max(floor_p if (_decoy_fv >= 10.0 or _cf > 0) else 5, _gal_hard, _cf)
            hit_live_spread = (ask > 0 and bid >= max(5, _hard_floor, int(round(ask * hit_ratio)))) or (ask <= 0 and bid >= max(5, _hard_floor))
            if qty > 0 and bid_q > 0 and bid >= max(5, _hard_floor) and (bid >= max(floor_p, int(round(ref_p * hit_ratio))) or hit_live_spread):
                actions.append(("sell_bid", iid, min(qty, bid_q), int(bid)))
                continue
            if used_sell_ords >= max_sell_ords:
                continue
            _ask_ref_v = float((_frec.get("ask_ref") or 0.0) if isinstance(_frec, dict) else 0.0)
            _ask_stns_n = int((_frec.get("ask_stations") or 0) if isinstance(_frec, dict) else 0)
            _fair_anchor = max(_oracle_fv, gal_bid, _ask_ref_v if _ask_stns_n >= 3 else 0.0) if (_oracle_fv >= 10.0) else 0.0
            _sell_cap = max(floor_p + 1, int(round(_fair_anchor * _max_sf_mult))) if (_max_sf_mult > 0.0 and _fair_anchor >= 10.0) else 0
            _tgt_inv = max(5, min(25, int(10000.0 / max(10.0, _oracle_fv)))) if _oracle_fv >= 10.0 else 25
            _inv_ratio = float(qty) / float(_tgt_inv)             # unlisted units, as before
            # Avellaneda-Stoikov (2008) ask-side inventory skew: heavy inventory converts to cash fast
            _as_cap = 0
            if _oracle_fv >= 10.0 and bool(sell_cfg.get("avellaneda_stoikov_ask", True)):
                _as_p, _as_hit = _mg_s.as_ask_price(
                    ask, bid, _frec if isinstance(_frec, dict) else _oracle_fv,
                    inv_ratio=_inv_ratio, floor_p=floor_p, undercut_cr=undercut,
                    max_fair_mult=(_max_sf_mult if _max_sf_mult > 0.0 else 1.85),
                )
                if _as_hit and qty > 0 and bid_q > 0 and bid >= max(5, _hard_floor):
                    actions.append(("sell_bid", iid, min(qty, bid_q), int(bid)))
                    continue
                if _inv_ratio > 1.0 and _as_p > 0:
                    _as_cap = max(floor_p, _as_p)
            stale = False
            if my_min_sell > 0:
                # Quote age: since its price was last set or it last filled (bursar_sells.json order life cycle).
                anchors = []
                for o in mine:
                    oid_s = str(o.get("order_id") or "")
                    meta = (order_meta or {}).get(oid_s) if isinstance((order_meta or {}).get(oid_s), dict) else None
                    if meta:
                        anchors.append(max(int(meta.get("priced_at") or meta.get("first_seen") or _now), int(meta.get("filled_at") or 0)))
                    else:
                        anchors.append(int((order_first_seen or {}).get(oid_s) or _now))
                newest = max(anchors) if anchors else int(_now)
                oid0 = min(str(o.get("order_id") or "") for o in mine)
                jit = ((zlib.crc32(oid0.encode("ascii", "replace")) % 1001) / 500.0 - 1.0) * _stale_jit
                stale = _stale_m > 0 and (_now - newest) / 60.0 >= _stale_m * (1.0 + jit)
            # A thin rival ask under our standing listing (1-2 units, design review W9/W13) does not drag the whole
            # listing down: only an ask with depth >= max(undercut_min_qty, undercut_min_share x our listed units)
            # is undercut; a thin one leaves our quote to the slow stale step.
            _uc_min_q = int(sell_cfg["undercut_min_qty"]) if sell_cfg.get("undercut_min_qty") is not None else 5
            _uc_share = float(sell_cfg["undercut_min_share"]) if sell_cfg.get("undercut_min_share") is not None else 0.15
            _thin_under = bool(my_min_sell > 0 and ask > 0 and my_min_sell > int(ask)
                               and _ask_q < max(_uc_min_q, int(math.ceil(_uc_share * listed))))
            if my_min_sell > 0 and (ask <= 0 or my_min_sell <= int(ask) or _thin_under):
                # We hold the best ask: an unfilled stale quote first comes down to the guard's ask when it stands
                # above reprice_above_fair_mult x fair, then steps down stale_step_pct per stale interval.
                target_p = max(floor_p, my_min_sell)
                if stale and my_min_sell > floor_p:
                    if _rp_mult > 0.0 and _oracle_fv >= 10.0 and _cf <= 0 and _risk in ("", "LOW") and my_min_sell > _rp_mult * _oracle_fv:
                        _g_ask, _ = _mg_s.as_ask_price(ask, bid, _frec if isinstance(_frec, dict) else _oracle_fv,
                                                       inv_ratio=_inv_ratio, floor_p=floor_p, undercut_cr=undercut,
                                                       max_fair_mult=max(1.25, _rp_mult))
                        target_p = max(floor_p, min(my_min_sell, int(_g_ask), int(round(_rp_mult * _oracle_fv))))
                    else:
                        stepped = max(floor_p, int(round(my_min_sell * (1.0 - _stale_pct))))
                        if stepped == my_min_sell and my_min_sell > floor_p:
                            stepped = my_min_sell - 1
                        target_p = stepped
            else:
                target_p = max(floor_p, int(ask) - undercut) if ask > 0 else max(floor_p, int(round(ref_p * 1.02)))
            if _sell_cap > 0 and target_p > _sell_cap:
                target_p = max(floor_p, _sell_cap)
            if _as_cap > 0 and target_p > _as_cap:
                target_p = max(floor_p, _as_cap)
            if bid > 0 and target_p <= int(bid):
                if qty > 0 and bid_q > 0 and bid >= max(5, _hard_floor):
                    actions.append(("sell_bid", iid, min(qty, bid_q), int(bid)))
                    continue
                target_p = max(_hard_floor, int(bid) + 1)
            for o in mine:
                if int(o.get("price_each") or 0) != target_p and o.get("order_id"):
                    actions.append(("sell_modify", iid, o["order_id"], target_p))
            more = max(0, qty)                                    # every stored unit is unlisted
            if more > 0:
                actions.append(("sell_create", iid, more, target_p))
            if mine or more > 0:
                used_sell_ords += 1

    excl_buy = set(str(x) for x in (buy_cfg.get("exclude_buy_items") or []))
    _rbw_pre = policy.get("ridgecrest_public_buy_walls") if isinstance(policy, dict) and isinstance(policy.get("ridgecrest_public_buy_walls"), dict) else {}
    _rbw_min_tr_pre = int(_rbw_pre["min_treasury_cr"]) if _rbw_pre.get("min_treasury_cr") is not None else 500000
    _rbw_keep_iids = set()
    _rbw_bases = {str(_rbw_pre.get("base") or "a2cee88abdcb31db229c04315f0ef6e1")}
    if _rbw_pre.get("owned_stations", False) and owned_station_ids:
        _rbw_bases |= {str(x) for x in owned_station_ids if x}
    if (
        _rbw_pre.get("enabled", False)
        and str(base_id or "") in _rbw_bases
        and not (_rbw_min_tr_pre > 0 and treasury_cr is not None and int(treasury_cr) < _rbw_min_tr_pre)
    ):
        _rbw_ms_pre = int(_rbw_pre.get("max_stock_per_item") or 500)
        for _wi in (_rbw_pre.get("items") or []):
            _ws = str(_wi or "")
            if _ws and (_rbw_ms_pre <= 0 or int((stored_items or {}).get(_ws) or 0) < _rbw_ms_pre):
                _rbw_keep_iids.add(_ws)

    _mm_cfg = policy.get("mm_spread") if isinstance(policy, dict) and isinstance(policy.get("mm_spread"), dict) else {}
    _mm_min_tr = int(_mm_cfg["min_treasury_cr"]) if _mm_cfg.get("min_treasury_cr") is not None else 0
    _mm_tr_ok = bool(_mm_cfg.get("enabled", False)) and not (_mm_min_tr > 0 and treasury_cr is not None and int(treasury_cr) < _mm_min_tr)
    _want_pre = {k: v for k, v in (open_needs or {}).items() if k not in excl_buy} if (buy_cfg.get("enabled", True) and buy_cfg.get("use_needs_tsv", True)) else {}
    for _ex_i in (buy_cfg.get("extra_items") or []) if buy_cfg.get("enabled", True) else []:
        if isinstance(_ex_i, str) and _ex_i not in excl_buy:
            _want_pre.setdefault(_ex_i, int(buy_cfg.get("max_units_per_order") or 200))
    _rc_pre = policy.get("resort_restock") if isinstance(policy, dict) and isinstance(policy.get("resort_restock"), dict) else {}
    if _rc_pre.get("enabled", False) and resort_shortfalls:
        for _ri, _rq in dict(resort_shortfalls or []).items():
            if _ri not in excl_buy:
                _want_pre[_ri] = max(int(_want_pre.get(_ri) or 0), int(_rq))
    _excl_mm = set(PROTECTED_ITEMS) | set(reserved or ()) | excl_buy | set(_want_pre.keys()) | _rbw_keep_iids
    _mm_keep_eval = {}
    if _mm_tr_ok:
        for _miid in sorted(own_buy.keys()):
            if _miid in _excl_mm:
                continue
            _ev = _eval_mm_spread_item(
                _miid, (book or {}).get(_miid), (fair_price_map or {}).get(_miid),
                stored_items, own_sell, own_buy, same_station_cltv_buys, _mm_cfg, _excl_mm,
            )
            if _ev[0]:
                _mm_keep_eval[_miid] = _ev
    _protected_own_buys = _rbw_keep_iids | set(_mm_keep_eval.keys())

    if not buy_cfg.get("enabled", True) and buy_cfg.get("unwind_when_off", True):
        for iid, mine in sorted(own_buy.items()):
            if iid in _protected_own_buys:
                continue
            for o in mine:
                if o.get("order_id"):
                    actions.append(("buy_cancel", iid, o["order_id"]))
            own_buy[iid] = []

    _min_tr = int(buy_cfg.get("min_treasury_cr") or 0)
    _tr_ok = not (_min_tr > 0 and treasury_cr is not None and int(treasury_cr) < _min_tr)
    if buy_cfg.get("enabled", True):
        raw_cap = buy_cfg.get("max_escrow_per_station")
        max_escrow = int(raw_cap) if raw_cap is not None else 0
        max_buy_ords = int(buy_cfg.get("max_orders_per_station") or 4)
        max_units = int(buy_cfg.get("max_units_per_order") or 200)
        max_ratio = float(buy_cfg.get("max_unit_price_ratio") or 0.90)
        outbid = max(1, int(buy_cfg.get("outbid_cr") or 1))
        free_cash = max(0, int(credits or 0) - min_keep)
        cash_avail = min(max_escrow, free_cash) if max_escrow > 0 else free_cash
        want_items = dict(_want_pre)
        f_open = fleet_open_buys if isinstance(fleet_open_buys, dict) else {}
        cancelled_buy_iids = set()
        if buy_cfg.get("unwind_excess", True):
            for iid, mine in sorted(own_buy.items()):
                if iid in _protected_own_buys:
                    continue
                tot_need = int(want_items.get(iid) or 0)
                other_q = int(f_open.get(iid) or 0)
                listed_here = sum(int(o.get("remaining") or 0) for o in mine)
                if tot_need <= 0 or (fleet_open_buys is not None and _is_excess_buy(listed_here, tot_need, other_q, max_units)):
                    for o in mine:
                        if o.get("order_id"):
                            actions.append(("buy_cancel", iid, o["order_id"]))
                    own_buy[iid] = []
                    cancelled_buy_iids.add(iid)
        used_buy_ords = 0
        for iid, need_qty in (sorted(want_items.items(), key=lambda kv: (-int(kv[1]), kv[0])) if _tr_ok else []):
            if used_buy_ords >= max_buy_ords or cash_avail <= 0:
                break
            if iid in cancelled_buy_iids:
                continue
            other_q = int(f_open.get(iid) or 0)
            fleet_rem = max(0, int(need_qty) - other_q)
            if fleet_rem <= 0 and not (own_buy.get(iid) or []):
                continue
            row = (book or {}).get(iid)
            if not isinstance(row, dict):
                continue
            bid = float(row.get("best_buy") or 0)
            ask = float(row.get("best_sell") or 0)
            if bid <= 0 and ask <= 0:
                continue
            # Anti-self-outbid: never compete with another CLTV Bursar already bidding this item at THIS station!
            if same_station_cltv_buys and iid in same_station_cltv_buys and not (own_buy.get(iid) or []):
                continue
            gal_bid = float((live_market_vals or {}).get(iid) or 0)
            import market_guard as _mg_p
            ceiling = _mg_p.safe_buy_ceiling(iid, bid, ask, gal_bid, max_ratio=max_ratio, max_fair_mult=1.25)
            if ceiling < 1:
                continue
            if ceiling < 1:
                continue
            mine = own_buy.get(iid) or []
            my_max_buy = max((int(o.get("price_each") or 0) for o in mine if int(o.get("price_each") or 0) > 0), default=0)
            if my_max_buy > 0 and my_max_buy >= int(bid):
                # Already the top bid on the book: never outbid ourselves!
                target = my_max_buy
            else:
                target = int(bid) + outbid if bid > 0 else max(1, int(ceiling * 0.85))
            price = min(target, ceiling)
            if ask > 1 and price >= int(ask):
                price = int(ask) - 1
            if price < 1 or (price < 5 and ask <= 0):
                continue
            listed = sum(int(o.get("remaining") or 0) for o in mine)
            for o in mine:
                if int(o.get("price_each") or 0) != price and o.get("order_id"):
                    actions.append(("buy_modify", iid, o["order_id"], price))
            more = min(max(0, min(fleet_rem, max_units) - listed), int(cash_avail // price))
            if more > 0:
                actions.append(("buy_create", iid, more, price))
                cash_avail -= more * price
            if mine or more > 0:
                used_buy_ords += 1
    # ROI-ordered Ridgecrest Hospitality Restock carve-out (hard-capped, active once Treasury >= resort_restock.min_treasury_cr)
    _rc_cfg = policy.get("resort_restock") if isinstance(policy, dict) and isinstance(policy.get("resort_restock"), dict) else {}
    if _rc_cfg.get("enabled", False) and resort_shortfalls:
        _rc_min_tr = int(_rc_cfg["min_treasury_cr"]) if _rc_cfg.get("min_treasury_cr") is not None else 120000
        _rc_tr_ok = not (_rc_min_tr > 0 and treasury_cr is not None and int(treasury_cr) < _rc_min_tr)
        # Buy only where the goods reach the resort: the resort itself, or a lockbox hub the haulers collect from.
        _rc_bases = {str(_rc_cfg.get("base") or "a2cee88abdcb31db229c04315f0ef6e1")} | {str(x) for x in (restock_buy_bases or ()) if x}
        if str(base_id or "") not in _rc_bases:
            _rc_tr_ok = False
        if _rc_tr_ok:
            _rc_cap_cr = min(int(_rc_cfg.get("max_spend_per_pass_cr") or 12000), max(0, int(credits or 0) - min_keep))
            _rc_max_p = int(_rc_cfg.get("max_unit_price_cr") or 450)
            _rc_mult = float(_rc_cfg.get("max_fair_mult") or 1.35)
            _f_open_rc = fleet_open_buys if isinstance(fleet_open_buys, dict) else {}
            import market_guard as _mg_rc
            for iid, short_q in resort_shortfalls:
                if _rc_cap_cr < 50:
                    break
                row = (book or {}).get(iid)
                if not isinstance(row, dict):
                    continue
                ask = float(row.get("best_sell") or 0)
                ask_q = int(row.get("best_sell_qty") or 0)
                bid = float(row.get("best_buy") or 0)
                gal_bid = float((live_market_vals or {}).get(iid) or 0)
                ceil_rc = _mg_rc.safe_buy_ceiling(iid, bid, ask, gal_bid, max_ratio=1.0, max_fair_mult=_rc_mult)
                if ceil_rc <= 0:
                    continue                                  # fail closed: the guard gives no ceiling, no buy
                p_lim = min(_rc_max_p, ceil_rc)
                # Every item de-duplicated fleet-wide (no exemption): the shortfall less every open buy of ours.
                _own_here = sum(int(o.get("remaining") or 0) for o in (own_buy.get(iid) or []))
                rem_q = max(0, int(short_q) - int(_f_open_rc.get(iid) or 0) - _own_here)
                if rem_q <= 0:
                    continue
                if ask > 0 and ask_q > 0 and int(ask) <= p_lim:
                    bq = min(rem_q, ask_q, int(_rc_cap_cr // max(1, int(ask))))
                    if bq > 0:
                        actions.append(("resort_buy_ask", iid, bq, int(ask)))
                        _rc_cap_cr -= bq * int(ask)
                        continue
                if not _tr_ok and (not same_station_cltv_buys or iid not in same_station_cltv_buys) and not (own_buy.get(iid) or []):
                    bpr = min(p_lim, int(bid) + 1 if bid > 0 else max(15, int(p_lim * 0.75)))
                    if ask > 1 and bpr >= int(ask):
                        bpr = int(ask) - 1
                    if bpr >= 5:
                        bq = min(rem_q, int(_rc_cap_cr // bpr))
                        if bq > 0:
                            actions.append(("buy_create", iid, bq, bpr))
                            _rc_cap_cr -= bq * bpr
    # Las Vegas Ridgecrest public standing buy-walls for starter ores/ice/loot (only at Ridgecrest!)
    _rbw = policy.get("ridgecrest_public_buy_walls") if isinstance(policy, dict) and isinstance(policy.get("ridgecrest_public_buy_walls"), dict) else {}
    if _rbw.get("enabled", False) and str(base_id or "") in _rbw_bases:
        _rbw_min_tr = int(_rbw["min_treasury_cr"]) if _rbw.get("min_treasury_cr") is not None else 500000
        if not (_rbw_min_tr > 0 and treasury_cr is not None and int(treasury_cr) < _rbw_min_tr):
            _rbw_cap = min(int(_rbw.get("max_escrow_cr") or 20000), max(0, int(credits or 0) - min_keep))
            _rbw_units = max(1, int(_rbw.get("max_units_per_item") or 100))
            _rbw_max_stock = int(_rbw.get("max_stock_per_item") or 500)
            _rbw_ore_u = int(_rbw.get("ore_max_units_per_item") or _rbw_units)
            _rbw_ore_s = int(_rbw.get("ore_max_stock_per_item") or _rbw_max_stock)
            _rbw_max_p = int(_rbw.get("max_unit_price_cr") or 0)
            _rbw_ratio = float(_rbw.get("price_ratio") or 0.80)
            already_acted = {a[1] for a in actions if len(a) > 1 and a[0] in ("buy_create", "buy_modify", "resort_buy_ask")}
            for _wi in (_rbw.get("items") or []):
                if _rbw_cap < 50:
                    break
                iid = str(_wi or "")
                if not iid or iid in already_acted:
                    continue
                _is_raw = iid.endswith("_ore") or iid in ("energy_crystal", "raw_grazer_meat", "grazer_hide")
                _u_lim = _rbw_ore_u if _is_raw else _rbw_units
                _s_lim = _rbw_ore_s if _is_raw else _rbw_max_stock
                have_q = int((stored_items or {}).get(iid) or 0)
                if _s_lim > 0 and have_q >= _s_lim:
                    continue
                mine = own_buy.get(iid) or []
                listed = sum(int(o.get("remaining") or 0) for o in mine)
                room_stock = max(0, _s_lim - have_q) if _s_lim > 0 else _u_lim
                need_q = max(0, min(_u_lim, room_stock) - listed)
                if need_q <= 0:
                    continue
                row = (book or {}).get(iid) if isinstance(book, dict) else None
                ask = float(row.get("best_sell") or 0) if isinstance(row, dict) else 0.0
                bid = float(row.get("best_buy") or 0) if isinstance(row, dict) else 0.0
                _frec_w = (fair_price_map or {}).get(iid)
                _fp_w = float(_frec_w.get("fair_price") if isinstance(_frec_w, dict) else (_frec_w or 0))
                ref_v = float((live_market_vals or {}).get(iid) or _fp_w or 0)
                if ref_v <= 0:
                    continue
                bpr = max(2, int(round(ref_v * _rbw_ratio)))
                if bid > 0:
                    bpr = min(max(bpr, int(bid) + 1), max(2, int(round(ref_v * 1.05))))
                if _rbw_max_p > 0:
                    bpr = min(bpr, _rbw_max_p)
                if ask > 1 and bpr >= int(ask):
                    bpr = int(ask) - 1
                if bpr < 2:
                    continue
                bq = min(need_q, int(_rbw_cap // bpr))
                if bq > 0:
                    actions.append(("buy_create", iid, bq, bpr))
                    _rbw_cap -= bq * bpr
                    already_acted.add(iid)
    # Guarded 2-sided passive Spread Market-Making (mm_spread): Avellaneda-Stoikov skew + market_guard v2
    if _mm_tr_ok:
        _mm_max_ords = max(1, int(_mm_cfg.get("max_orders_per_station") or 3))
        _mm_max_units = max(1, int(_mm_cfg.get("max_units_per_order") or 20))
        _mm_max_val = float(_mm_cfg.get("max_item_value_cr") or 4000.0)
        _mm_max_esc = int(_mm_cfg.get("max_escrow_per_station") or 12000)
        _already_spent = sum(int(a[2]) * int(a[3]) for a in actions if len(a) >= 4 and a[0] in ("buy_create", "resort_buy_ask"))
        _mm_free_cash = max(0, int(credits or 0) - min_keep - _already_spent)
        _open_mm_esc = 0
        for _miid in _mm_keep_eval:
            for _mo in (own_buy.get(_miid) or []):
                _open_mm_esc += int(_mo.get("remaining") or 0) * int(_mo.get("price_each") or 0)
        _mm_cash_avail = min(max(0, _mm_max_esc - _open_mm_esc), _mm_free_cash)
        _used_mm_ords = 0
        # 4a. Maintain existing valid mm_spread orders (hold / step-down on skew / step-up within bid_cap)
        for _miid, _ev in sorted(_mm_keep_eval.items(), key=lambda kv: kv[1][7], reverse=True):
            _ok, _target, _bcap, _qroom, _fp, _ask, _stns, _sc = _ev
            _mine = own_buy.get(_miid) or []
            if _used_mm_ords >= _mm_max_ords:
                for _mo in _mine:
                    if _mo.get("order_id"):
                        actions.append(("buy_cancel", _miid, _mo["order_id"]))
                continue
            for _mo in _mine:
                if int(_mo.get("price_each") or 0) != _target and _mo.get("order_id"):
                    actions.append(("buy_modify", _miid, _mo["order_id"], _target))
            _used_mm_ords += 1
        # 4b. Open new guarded mm_spread orders ranked by station depth & expected spread profit
        if _used_mm_ords < _mm_max_ords and _mm_cash_avail >= 50:
            _acted_iids = {a[1] for a in actions if len(a) > 1 and a[0] in ("buy_create", "buy_modify", "resort_buy_ask", "mm_buy_create")} | set(_mm_keep_eval.keys())
            _cands = []
            for _ciid, _crow in (book or {}).items():
                if _ciid in _acted_iids or _ciid in _excl_mm or (own_buy.get(_ciid) or []):
                    continue
                _cev = _eval_mm_spread_item(
                    _ciid, _crow, (fair_price_map or {}).get(_ciid),
                    stored_items, own_sell, own_buy, same_station_cltv_buys, _mm_cfg, _excl_mm,
                )
                if _cev[0]:
                    _cands.append((_cev[7], _ciid, _cev))
            _cands.sort(key=lambda x: (x[0], x[1]), reverse=True)
            for _sc, _ciid, _cev in _cands:
                if _used_mm_ords >= _mm_max_ords or _mm_cash_avail < 50:
                    break
                _, _target, _bcap, _qroom, _fp, _ask, _stns, _ = _cev
                _val_cap_u = int(_mm_max_val // _target) if _mm_max_val > 0 else _mm_max_units
                _qty = min(_mm_max_units, _qroom, _val_cap_u, int(_mm_cash_avail // _target))
                if _qty <= 0:
                    continue
                actions.append(("mm_buy_create", _ciid, _qty, _target))
                _mm_cash_avail -= _qty * _target
                _used_mm_ords += 1
    return actions


def _option(args, flag, default=""):
    return args[args.index(flag) + 1] if flag in args and args.index(flag) + 1 < len(args) else default


def _heartbeat(order_path, every=60):
    stop_ev = threading.Event()
    try:
        orig_ino = os.stat(order_path).st_ino
    except OSError:
        orig_ino = None

    def beat(_stat=os.stat, _utime=os.utime):
        while not stop_ev.wait(every):
            try:
                st = _stat(order_path)
                if orig_ino is not None and st.st_ino != orig_ino:
                    return
                _utime(order_path)
            except OSError:
                return

    t = threading.Thread(target=beat, name="bursar-hb", daemon=True)
    t.stop = stop_ev.set
    t.start()
    return t


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        sys.exit("USAGE: bursar.py <pilot> [--minutes 30] [--route bursar-network] [--policy game/bursar-policy.json] [--station sys:poi:base]")
    pilot = args[0]
    division.require(pilot)
    minutes = float(_option(args, "--minutes", "30"))
    route_id = _option(args, "--route", "bursar-network")
    policy_path = _option(args, "--policy", "") or None
    explicit_station = _option(args, "--station", "") or None

    policy = load_policy(policy_path)
    p_enc = urllib.parse.quote(pilot, safe="")
    order_path = DATA / "fleet" / "orders" / (pilot + ".json")
    stop_files = (DATA / "fleet" / "host" / "stop" / pilot, DATA / "fleet" / "host" / "stop" / ship_file_name(pilot))
    started = time.time()
    notes = []

    def say(msg):
        print("%s | %s | %s" % (utc_now(), pilot, msg), flush=True)

    def raw(action, params=None, group="spacemolt"):
        _, d = _call_json("POST", "/accounts/%s/raw" % p_enc, {"toolGroup": group, "action": action, "params": params or {}}, timeout=120)
        return d if isinstance(d, dict) else {}

    def body(d):
        sc = d.get("structuredContent") if isinstance(d, dict) else None
        return sc if isinstance(sc, dict) else {}

    def get_credits():
        _, d = _call_json("GET", "/accounts/%s" % p_enc, timeout=60)
        return int(((d.get("state") or {}).get("credits")) or 0) if isinstance(d, dict) else 0

    def get_cargo():
        _, rows = _call_json("GET", "/accounts/%s/state/cargo" % p_enc, timeout=60)
        return {r.get("item_id"): int(r.get("quantity") or 0) for r in rows if isinstance(r, dict)} if isinstance(rows, list) else {}

    def run_goal(gtype, options, tries=3):
        waited = 0
        ans = {}
        while tries > 0:
            st, ans = _call_json("POST", "/accounts/%s/goal" % p_enc, {"type": gtype, "options": options}, timeout=900)
            if st == 200 and isinstance(ans, dict) and ans.get("success"):
                return True, str(ans.get("message") or "")
            err = str((ans.get("error") or ans.get("message") or st) if isinstance(ans, dict) else ans)
            if "already executing" in err and waited < 30:
                waited += 1
                time.sleep(10)
                continue
            tries -= 1
            time.sleep(10)
        msg = str((ans.get("message") or ans.get("error") or "") if isinstance(ans, dict) else ans)[:120]
        return False, msg

    def get_stored(base_id):
        d = body(raw("view", {"station_id": base_id}, group="spacemolt_storage"))
        rows = d.get("items") or d.get("storage") or []
        out = {}
        for r in rows if isinstance(rows, list) else []:
            if isinstance(r, dict) and r.get("item_id"):
                out[str(r["item_id"])] = out.get(str(r["item_id"]), 0) + int(r.get("quantity") or 0)
        return out

    def save_station(base_id, sys_id):
        items = [i for i in (body(raw("view_market", {}, group="spacemolt_market")).get("items") or []) if isinstance(i, dict)]
        if items:
            rows = [{k: i.get(k) for k in ("item_id", "item_name", "category", "best_buy", "best_buy_qty", "buy_quantity", "best_sell", "best_sell_qty", "sell_quantity")} for i in items]
            write_json(DATA / "market" / ("%s.json" % base_id), {"base": base_id, "system": sys_id, "read_at": utc_now(), "source": "view_market, bursar docked", "items": rows})
        board = [m for m in (body(raw("get_missions")).get("missions") or []) if isinstance(m, dict)]
        if board:
            keep = [{k: m.get(k) for k in ("template_id", "mission_id", "title", "type", "difficulty", "rewards", "objectives", "expires_in_ticks", "giver")} for m in board]
            write_json(DATA / "missions" / ("%s.json" % base_id), {"base": base_id, "system": sys_id, "read_at": utc_now(), "source": "get_missions, bursar docked", "missions": keep})
        return {str(i.get("item_id")): i for i in items if i.get("item_id")}

    tenure = {"reached": "", "stop": ""}

    def stop_requested():
        if (DATA / "fleet" / "STOP").exists():
            tenure["stop"] = "fleet STOP"
            return "fleet STOP"
        for sf in stop_files:
            if sf.exists():
                try:
                    sf.unlink()
                except OSError:
                    pass
                tenure["stop"] = "per-pilot stop file"
                return "per-pilot stop file"
        return ""

    def own_orders_at(station_id=None, pages=5):
        """Our orders at a station, every page (view_orders answers 20 a page by default, 50 at most).
        Without station_id: the docked station. With it: works remotely (a query, not tick-limited)."""
        out = []
        for pg in range(1, max(1, int(pages)) + 1):
            prm = {"page": pg, "page_size": 50}
            if station_id:
                prm["station_id"] = str(station_id)
            b = body(raw("view_orders", prm, group="spacemolt_market"))
            out.extend(o for o in (b.get("orders") or []) if isinstance(o, dict))
            if not b.get("has_more"):
                break
        return out

    write_json(order_path, {"pilot": pilot, "what": "bursar " + route_id, "since": utc_now(), "pid": os.getpid()})
    hb = _heartbeat(order_path)
    before = get_credits()
    finished = []

    def cleanup():
        if finished:
            return
        finished.append(True)
        try:
            hb.stop()
        except Exception:
            pass
        _ten_c = policy.get("station_tenure") or {}
        if tenure["reached"] and not tenure["stop"] and not (DATA / "fleet" / "STOP").exists() and bool(_ten_c.get("enabled", True)):
            # Station tenure: keep the claim across the gap to the next run instead of freeing the station.
            try:
                park_claim(DATA, pilot, tenure["reached"], ttl_s=float(_ten_c.get("park_ttl_s") or 600))
            except Exception:
                release_claim(DATA, pilot)
        else:
            release_claim(DATA, pilot)
        after = get_credits()
        mins = round((time.time() - started) / 60.0, 1)
        row = {
            "route": route_id, "kind": "bursar", "pilot": pilot,
            "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
            "minutes": mins, "credits_before": before, "credits_after": after,
            "delta": after - before if before and after else 0,
            "one_time": 0, "notes": notes[:12],
        }
        runs = DATA / "routes" / "runs.jsonl"
        runs.parent.mkdir(parents=True, exist_ok=True)
        with open(runs, "a", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.write(json.dumps(row, separators=(",", ":")) + "\n")
        print("RESULT %s: bursar %s | %.1f min | credits %d -> %d (%+d cr) | %s"
              % (pilot, route_id, mins, before, after, after - before, "; ".join(notes[:4]) or "ok"), flush=True)
        try:
            cur = read_json(order_path, {})
            if isinstance(cur, dict) and cur.get("pid") == os.getpid() and cur.get("what") == "bursar " + route_id:
                order_path.unlink()
        except OSError:
            pass

    _s_cfg0 = policy.get("sell") or {}
    _ledger_ttl = int(_s_cfg0["ledger_ttl_s"]) if _s_cfg0.get("ledger_ttl_s") is not None else 21600
    try:
        ship_doc = read_json(DATA / "fleet" / "ships" / ship_file_name(pilot), {})
        unwind_bases = set()
        buy_pol = policy.get("buy") or {}
        _mm_on0 = bool((policy.get("mm_spread") or {}).get("enabled", False))
        _need_startup_scan = (
            (not buy_pol.get("enabled", True) and buy_pol.get("unwind_when_off", True))
            or (buy_pol.get("enabled", True) and buy_pol.get("unwind_excess", True) and not _mm_on0)
        )
        if _need_startup_scan:
            open_n0, _, _ = load_needs_and_reserves(REPO, DATA)
            first = raw("view_orders", {}, group="spacemolt_market")
            n_buy, at = order_stations(body(first).get("hint") or first.get("error") or "")
            st_buy_rows = {}
            st_others = {}
            for st_id in at if n_buy > 0 else []:
                rows = body(raw("view_orders", {"station_id": st_id}, group="spacemolt_market")).get("orders") or []
                brows = [o for o in rows if isinstance(o, dict) and str(o.get("side") or o.get("order_type") or "").lower() == "buy" and int(o.get("remaining") or 0) > 0]
                if not brows:
                    continue
                st_others[st_id] = sync_fleet_buys(DATA, pilot, st_id, rows)
                st_buy_rows[st_id] = brows
            unwind_bases = compute_startup_unwind_bases(
                policy, open_n0, st_buy_rows, st_others, owned_station_ids=_owned_station_ids(DATA),
            )
            if unwind_bases:
                notes.append("unwind %d" % len(unwind_bases))
        _bo = _backoff_get(DATA, pilot) if not explicit_station else None
        if _bo:
            # A failed trip or claim waits out its back-off here: no claim, no game command, no fuel, one run row.
            _bo_end = min(float(_bo.get("until") or 0), started + max(2.0, minutes) * 60.0)
            say("back-off until %s (failure %d: %s)" % (time.strftime("%H:%M:%SZ", time.gmtime(float(_bo.get("until") or 0))),
                                                         int(_bo.get("n") or 0), str(_bo.get("why") or "")[:80]))
            notes.append("backoff: %s" % str(_bo.get("why") or "")[:50])
            while time.time() < _bo_end and not stop_requested():
                time.sleep(5)
            return 0
        _cdiag = {}
        claim = claim_station(DATA, REPO, pilot, ship_doc, policy, explicit_station=explicit_station,
                              unwind_bases=unwind_bases, diag=_cdiag)
        if not claim:
            if _cdiag.get("fuel_skipped"):
                _sm = "stranded: fuel %s < %s for the nearest free station" % (int(float(_cdiag.get("fuel") or 0)), _cdiag.get("need_min"))
                say(_sm)
                notes.append(_sm[:60])
                _backoff_set(DATA, pilot, _sm, policy)
                return 0
            say("no unstaffed Exchange station available under max_per_station=%s" % policy.get("max_per_station", 1))
            notes.append("all stations staffed: not reached")
            time.sleep(10)
            return 0

        sys_id, poi_id, base_id = claim["system"], claim["poi"], claim["base"]
        say("claimed station %s (%s:%s)%s" % (base_id, sys_id, poi_id, (" stay: %s" % claim["stay"]) if claim.get("stay") else ((" relocate: %s" % claim["relocate"]) if claim.get("relocate") else "")))
        notes.append("station %s" % base_id)
        if claim.get("stay"):
            notes.append("stay: %s" % str(claim["stay"])[:40])
        elif claim.get("relocate"):
            notes.append("relocate: %s" % str(claim["relocate"])[:40])

        _cur_dock = str(ship_doc.get("docked") or "").strip()
        if _cur_dock and _cur_dock != str(base_id):
            try:
                _old_ord = own_orders_at(_cur_dock)
                _old_buys = [
                    o for o in _old_ord
                    if isinstance(o, dict)
                    and str(o.get("side") or o.get("order_type") or "").lower() == "buy"
                    and int(o.get("remaining") or 0) > 0
                    and o.get("order_id")
                ]
                _canc_old = set()
                _rel_cr = 0
                for _ob in _old_buys:
                    _oid = str(_ob["order_id"])
                    _cr = raw("cancel_order", {"order_id": _oid}, group="spacemolt_market")
                    time.sleep(TICK)
                    if "error" not in _cr:
                        _canc_old.add(_oid)
                        _rel_cr += int(_ob.get("remaining") or 0) * int(_ob.get("price_each") or _ob.get("price") or 0)
                if _canc_old:
                    _rem_ord = [o for o in _old_ord if str(o.get("order_id") or "") not in _canc_old]
                    sync_fleet_buys(DATA, pilot, _cur_dock, _rem_ord, skip_fill_oids=_canc_old, book_fills=False)
                    if _rel_cr > 0:
                        _book_escrow(DATA, pilot, "released", _rel_cr)
                    say("relocate_unwind %d buy orders (%d cr escrow) @ %s -> %s" % (len(_canc_old), _rel_cr, _cur_dock, base_id))
                # Our sells there would stand unmanaged once we leave (no desk reprices them; cancel needs docking
                # at the order's station): take them down, the goods go back to our storage at that station.
                _old_sells = [str(o["order_id"]) for o in _old_ord if isinstance(o, dict) and o.get("order_id")
                              and str(o.get("side") or o.get("order_type") or "").lower() == "sell" and int(o.get("remaining") or 0) > 0]
                if _old_sells and bool((policy.get("sell") or {}).get("cancel_sells_on_relocate", True)):
                    _canc_s = set()
                    for _i0 in range(0, len(_old_sells), 50):
                        _chunk = _old_sells[_i0:_i0 + 50]
                        _cs = raw("cancel_order", {"order_ids": _chunk}, group="spacemolt_market")
                        time.sleep(TICK)
                        if "error" not in _cs:
                            _canc_s.update(_chunk)
                    try:
                        _left = own_orders_at(_cur_dock)
                    except Exception:
                        _left = [o for o in _old_ord if str(o.get("order_id") or "") not in _canc_s]
                    sync_fleet_sells(DATA, pilot, _cur_dock, _left, ttl_s=_ledger_ttl)
                    say("relocate_unwind %d sell orders @ %s -> %s" % (len(_canc_s), _cur_dock, base_id))
            except Exception as _re:
                say("relocate_unwind err: %s" % str(_re)[:80])

        ok, msg = run_goal("prepare-at-station", {"systemId": sys_id, "poiId": poi_id, "baseId": base_id, "refuel": True})
        if (not ok) and "insufficient fuel" in str(msg or "").lower():
            try:
                _lanes_b, _ = fuelplan.chart(REPO / "game")
                _fars_b = fuelplan.strongholds(REPO / "game")
                _st_b = {s: v for s, v in fuelplan.fuel_stations(DATA).items() if s not in _fars_b}
                _cur_sys_b = str(ship_doc.get("system") or "")
                _skip_b = set()
                for _hi in range(2):
                    _near_b = fuelplan.nearest_fuel(_lanes_b, _cur_sys_b, _st_b, skip=_skip_b) if _cur_sys_b else None
                    if not _near_b:
                        break
                    _skip_b.add(_near_b[3])
                    say("refuel staging hop -> %s (%s)" % (_near_b[1], _near_b[3]))
                    _ok_h, _msg_h = run_goal("prepare-at-station", {"systemId": _near_b[1], "poiId": _near_b[2], "baseId": _near_b[3], "refuel": True})
                    if not _ok_h:
                        break
                    _cur_sys_b = _near_b[1]
                    ok, msg = run_goal("prepare-at-station", {"systemId": sys_id, "poiId": poi_id, "baseId": base_id, "refuel": True})
                    if ok or ("insufficient fuel" not in str(msg or "").lower()):
                        break
            except Exception as _fe:
                say("refuel staging err: %s" % str(_fe)[:80])
        if not ok:
            say("could not reach %s: %s" % (base_id, msg))
            notes.append("unreachable: %s" % msg[:60])
            try:
                _bo2 = _backoff_set(DATA, pilot, "unreachable %s: %s" % (base_id, str(msg or "")[:60]), policy)
                if _bo2:
                    notes.append("backoff %ds" % int(float(_bo2["until"]) - time.time()))
            except Exception:
                pass
            if "access denied" in str(msg or "").lower() or "forbidden" in str(msg or "").lower():
                _bp = DATA / "fleet" / "bursar_blocked.json"
                _bd = read_json(_bp, {})
                if not isinstance(_bd, dict):
                    _bd = {}
                _bd = {k: v for k, v in _bd.items() if float(v or 0) > time.time()}
                _bd[str(base_id)] = int(time.time() + 86400)
                write_json(_bp, _bd)
            return 0

        tenure["reached"] = str(base_id)
        try:
            _backoff_clear(DATA, pilot)
        except Exception:
            pass
        until = started + max(2.0, minutes) * 60.0
        poll_s = max(60.0, float(policy.get("poll_interval_s") or 120))
        acted = 0
        _last_claim_hb = time.time()

        while time.time() < until and not stop_requested():
            try:
                if (time.time() - _last_claim_hb) >= 300.0:
                    try:
                        refresh_claim(DATA, pilot, base_id)
                        _last_claim_hb = time.time()
                    except Exception:
                        pass
                book = save_station(base_id, sys_id)
                open_needs, reserved, catalog_vals = load_needs_and_reserves(REPO, DATA)
                if base_id in _bursar_active_lockboxes(DATA):
                    # At a lockbox base the feedstock of our own fuel cells is cracked (fuel_trickle), never sold: not pulled
                    # out of faction storage for sale, not listed from the desk's own storage (a copy: the set is shared).
                    reserved = set(reserved) | fuel_feedstock_kept(policy)
                hold = get_cargo()
                for iid, q in list(hold.items()):
                    if q > 0 and iid not in PROTECTED_ITEMS:
                        raw("deposit", {"item_id": iid, "quantity": q, "target": "self", "source": "cargo"}, group="spacemolt_storage")
                        time.sleep(TICK)
                # Auto-sync live Bursar Traders into receivers.json so every hub has an active Receiver!
                try:
                    _sync_bursar_receivers(DATA, read_json(DATA / "fleet" / "bursar_claims.json", {}))
                except Exception:
                    pass
                # Pull marketable non-reserved Faction Lockbox surplus at this hub into Bursar storage for 0-fuel sale & crafting!
                if (policy.get("sell") or {}).get("sell_faction_storage", True) and base_id in _bursar_active_lockboxes(DATA) and _bursar_can_withdraw_faction(DATA, pilot):
                    try:
                        fd = body(raw("view", {"station_id": base_id, "target": "faction"}, group="spacemolt_storage"))
                        frows = fd.get("items") or fd.get("storage") or []
                        fac_here = {}
                        for fr in (frows if isinstance(frows, list) else []):
                            if isinstance(fr, dict) and fr.get("item_id"):
                                fac_here[str(fr["item_id"])] = fac_here.get(str(fr["item_id"]), 0) + int(fr.get("quantity") or 0)
                        _, sd_b = _call_json("GET", "/accounts/%s" % p_enc, timeout=20)
                        sh_b = ((sd_b.get("state") or {}).get("ship") or {}) if isinstance(sd_b, dict) else {}
                        free_h = max(0, int(sh_b.get("cargo_capacity") or 80) - int(sh_b.get("cargo_used") or 0))
                        # The goods the consolidation lane puts into faction storage are never pulled back out for sale.
                        _cf_cfg = policy.get("consolidate_to_faction") or {}
                        _no_pull = _consolidate_items(REPO, _cf_cfg) if isinstance(_cf_cfg, dict) and _cf_cfg.get("enabled", False) else set()
                        picks = _select_faction_surplus_to_pull(fac_here, book, set(reserved) | _no_pull, free_h, max_kinds=8, catalog_vals=catalog_vals, depot_floors=_central_depot_floors(REPO, base_id), item_sizes=_bursar_item_sizes(DATA))
                        for p_iid, p_q in picks:
                            rw = raw("withdraw", {"item_id": p_iid, "quantity": p_q, "target": "faction"}, group="spacemolt_storage")
                            time.sleep(TICK)
                            if "error" not in rw:
                                raw("deposit", {"item_id": p_iid, "quantity": p_q, "target": "self", "source": "cargo"}, group="spacemolt_storage")
                                time.sleep(TICK)
                                say("faction_pull %d %s -> self for sale/craft @ %s" % (p_q, p_iid, base_id))
                    except Exception:
                        pass
                stored = get_stored(base_id)
                # Officer Lockbox Bridge (disjoint from faction_pull -> zero ping-pong!):
                # If this Officer Bursar holds valuable goods (>= 25 cr fair) with NO fair local buyer OR fair local ask,
                # push them into Shared Faction Lockbox so our 95 Haulers carry them to the top galactic buyer!
                if base_id in _bursar_active_lockboxes(DATA) and _bursar_can_withdraw_faction(DATA, pilot) and stored:
                    try:
                        import market_guard as _mg_br
                        _, _sd_br = _call_json("GET", "/accounts/%s" % p_enc, timeout=20)
                        _sh_br = ((_sd_br.get("state") or {}).get("ship") or {}) if isinstance(_sd_br, dict) else {}
                        _free_br = max(0, int(_sh_br.get("cargo_capacity") or 0) - int(_sh_br.get("cargo_used") or 0))
                        _pushed_br = 0
                        for _bi, _bq in sorted(stored.items()):
                            if _pushed_br >= 4 or _free_br < 5:
                                break
                            _bq = int(_bq or 0)
                            if _bq <= 0 or _bi in PROTECTED_ITEMS or _bi in reserved:
                                continue
                            _fv_br = float((catalog_vals or {}).get(_bi) or 0.0)
                            if _fv_br < 25.0:
                                continue
                            _lrow = (book or {}).get(_bi) or {}
                            _lbid = float(_lrow.get("best_buy") or 0.0)
                            _lbq = int(_lrow.get("best_buy_qty") or _lrow.get("buy_quantity") or 0)
                            _lask = float(_lrow.get("best_sell") or 0.0)
                            _sfloor = _mg_br.safe_sell_floor(_bi, _lbid, _lask, _fv_br)
                            # Disjoint with faction_pull: NEITHER a fair local bid NOR a fair local ask exists here!
                            if (_lbid < _sfloor or _lbq < 1) and _lask < _sfloor:
                                _mv_q = min(_bq, _free_br)
                                if _mv_q >= 1:
                                    _rw_b = raw("withdraw", {"item_id": _bi, "quantity": _mv_q, "target": "self"}, group="spacemolt_storage")
                                    time.sleep(TICK)
                                    if "error" not in _rw_b:
                                        _rd_b = raw("deposit", {"item_id": _bi, "quantity": _mv_q, "target": "faction", "source": "cargo"}, group="spacemolt_storage")
                                        time.sleep(TICK)
                                        if "error" not in _rd_b:
                                            stored[_bi] = max(0, _bq - _mv_q)
                                            _pushed_br += 1
                                            say("lockbox_push %d %s (bid=%d ask=%d < floor=%d fair=%d) -> faction @ %s" % (_mv_q, _bi, int(_lbid), int(_lask), int(_sfloor), int(_fv_br), base_id))
                                        else:
                                            raw("deposit", {"item_id": _bi, "quantity": _mv_q, "target": "self", "source": "cargo"}, group="spacemolt_storage")
                                            time.sleep(TICK)
                    except Exception:
                        pass
                orders_resp = own_orders_at()
                # Consolidation lane: the resort's goods this desk holds here go from its personal storage into faction
                # storage, where the haulers' transfer jobs see them (never an item it lists here).
                try:
                    consolidate_to_faction(DATA, REPO, pilot, base_id, stored, orders_resp, policy, raw,
                                           values=catalog_vals, notes=notes, say=say)
                except Exception as _cte:
                    say("consolidate err: %s: %s" % (type(_cte).__name__, str(_cte)[:100]))
                    notes.append("consolidate err: %s" % type(_cte).__name__)
                cr = get_credits()
                try:
                    policy = load_policy(policy_path)
                except Exception:
                    pass
                eff_pol = policy
                try:
                    import upgrades as _upg
                    if pilot in _upg.protected_pilots(DATA):
                        eff_pol = json.loads(json.dumps(policy))
                        eff_pol.setdefault("buy", {})["enabled"] = False
                except Exception:
                    pass
                fleet_open_buys = sync_fleet_buys(DATA, pilot, base_id, orders_resp, book_fills=True)
                own_by_id = {str(o.get("order_id") or o.get("id") or ""): o for o in (orders_resp or []) if isinstance(o, dict)}
                cancelled_oids = set()
                _sells_doc = read_json(DATA / "fleet" / "bursar_sells.json", {})
                _p_ord_meta = (((_sells_doc.get("entries") or {}).get(pilot) or {}).get(base_id) or {}).get("orders") or {}
                _order_fs = {str(k): int(v.get("first_seen") or 0) for k, v in _p_ord_meta.items() if isinstance(v, dict) and v.get("first_seen")}
                _same_st_buys = set()
                try:
                    import market_guard as _mg_b
                    _, _bp_map = _mg_b.load_cltv_buy_orders(DATA)
                    for (_kb, _ki), _pset in _bp_map.items():
                        if _kb == str(base_id) and any(_op != str(pilot) for _op in _pset):
                            _same_st_buys.add(_ki)
                except Exception:
                    pass
                _fair_map_live = {}
                try:
                    import market_guard as _mg_live
                    _fair_map_live = _mg_live.load_fair_price_map(DATA)
                except Exception:
                    pass
                _rc_shortfalls = _load_resort_shortfalls(DATA, eff_pol)
                _rc_bases_l = _restock_buy_bases(DATA, eff_pol) if _rc_shortfalls else set()
                acts = plan_bursar_actions(book, stored, orders_resp, open_needs, reserved, catalog_vals, cr, eff_pol, fleet_open_buys=fleet_open_buys, order_first_seen=_order_fs, same_station_cltv_buys=_same_st_buys, fair_price_map=_fair_map_live, treasury_cr=_treasury_credits(DATA), resort_shortfalls=_rc_shortfalls, base_id=str(base_id), owned_station_ids=_owned_station_ids(DATA),
                                           order_meta=_p_ord_meta, catalog_base_values=_catalog_base_values(DATA), restock_buy_bases=_rc_bases_l)
                for act in acts:
                    if stop_requested() or time.time() >= until:
                        break
                    kind_a = act[0]
                    if kind_a == "sell_bid":
                        _, iid, qty, bp = act
                        raw("withdraw", {"item_id": iid, "quantity": qty, "target": "self"}, group="spacemolt_storage")
                        time.sleep(TICK)
                        d = raw("sell", {"item_id": iid, "quantity": qty}, group="spacemolt")
                        time.sleep(TICK)
                        say("sell_bid %d %s @ ~%d cr%s" % (qty, iid, bp, " ERR" if "error" in d else ""))
                        acted += 1
                    elif kind_a == "sell_modify":
                        _, iid, oid, np = act
                        d = raw("modify_order", {"order_id": oid, "new_price": np}, group="spacemolt_market")
                        time.sleep(TICK)
                        say("sell_modify %s -> %d cr%s" % (iid, np, " ERR" if "error" in d else ""))
                        acted += 1
                    elif kind_a == "sell_create":
                        _, iid, qty, np = act
                        d = raw("create_sell_order", {"item_id": iid, "quantity": qty, "price_each": np}, group="spacemolt_market")
                        time.sleep(TICK)
                        say("sell_create %d %s @ %d cr%s" % (qty, iid, np, " ERR" if "error" in d else ""))
                        acted += 1
                    elif kind_a == "buy_modify":
                        _, iid, oid, np = act
                        d = raw("modify_order", {"order_id": oid, "new_price": np}, group="spacemolt_market")
                        time.sleep(TICK)
                        if "error" not in d:
                            old_o = own_by_id.get(str(oid)) or {}
                            old_pr = int(old_o.get("price_each") or old_o.get("price") or 0)
                            old_rem = int(old_o.get("remaining") or old_o.get("quantity") or 0)
                            if old_pr > 0 and old_rem > 0 and int(np) != old_pr:
                                _book_escrow(DATA, pilot, "repriced", -(int(np) - old_pr) * old_rem)
                        say("buy_modify %s -> %d cr%s" % (iid, np, " ERR" if "error" in d else ""))
                        acted += 1
                    elif kind_a == "buy_cancel":
                        _, iid, oid = act
                        d = raw("cancel_order", {"order_id": oid}, group="spacemolt_market")
                        time.sleep(TICK)
                        if "error" not in d:
                            cancelled_oids.add(str(oid))
                            old_o = own_by_id.get(str(oid)) or {}
                            old_pr = int(old_o.get("price_each") or old_o.get("price") or 0)
                            old_rem = int(old_o.get("remaining") or old_o.get("quantity") or 0)
                            if old_pr > 0 and old_rem > 0:
                                _book_escrow(DATA, pilot, "released", old_pr * old_rem)
                        say("buy_cancel %s %s%s" % (iid, oid[:8], " ERR" if "error" in d else ""))
                        acted += 1
                    elif kind_a == "resort_buy_ask":
                        _, iid, qty, ap_cr = act
                        _rc_e = eff_pol.get("resort_restock") or {}
                        _rc_capu = int(_rc_e["max_fleet_units_per_item_24h"]) if _rc_e.get("max_fleet_units_per_item_24h") is not None else 2 * max(1, int(_rc_e.get("target_stock_per_item") or 24))
                        qty = _restock_reserve(DATA, pilot, base_id, iid, int(qty), _rc_capu)
                        if qty <= 0:
                            continue
                        d = raw("buy", {"id": iid, "quantity": int(qty)}, group="spacemolt")
                        time.sleep(TICK)
                        ok_rb = "error" not in d
                        if ok_rb:
                            _rc_base = str((eff_pol.get("resort_restock") or {}).get("base") or "a2cee88abdcb31db229c04315f0ef6e1")
                            if str(base_id) == _rc_base:
                                raw("deposit", {"item_id": iid, "quantity": int(qty), "target": "faction", "source": "cargo"}, group="spacemolt_storage")
                                time.sleep(TICK)
                            else:
                                _dep_r = raw("deposit", {"item_id": iid, "quantity": int(qty), "target": "faction", "source": "cargo"}, group="spacemolt_storage")
                                time.sleep(TICK)
                                if isinstance(_dep_r, dict) and "error" in _dep_r:
                                    raw("deposit", {"item_id": iid, "quantity": int(qty), "target": "self", "source": "cargo"}, group="spacemolt_storage")
                                    time.sleep(TICK)
                        try:
                            _rr_p = DATA / "fleet" / "resort_restock.jsonl"
                            _rr_p.parent.mkdir(parents=True, exist_ok=True)
                            with open(_rr_p, "a", encoding="utf-8") as _rrf:
                                _rrf.write(json.dumps({"t": int(time.time()), "pilot": pilot, "base": str(base_id), "item": str(iid), "qty": int(qty), "unit_cr": int(ap_cr), "spend_cr": int(qty) * int(ap_cr) if ok_rb else 0, "ok": bool(ok_rb)}, separators=(",", ":")) + "\n")
                        except OSError:
                            pass
                        say("resort_buy_ask %d %s @ %d cr%s" % (qty, iid, ap_cr, "" if ok_rb else " ERR"))
                        acted += 1
                    elif kind_a == "buy_create":
                        _, iid, qty, np = act
                        _need_cap = int((open_needs or {}).get(iid) or 0)
                        if _need_cap <= 0 and iid in ((eff_pol.get("buy") or {}).get("extra_items") or []):
                            _need_cap = int((eff_pol.get("buy") or {}).get("max_units_per_order") or 200)
                        _grant = reserve_fleet_buy(DATA, pilot, base_id, iid, qty, max(_need_cap, int(qty))) if _need_cap > 0 else int(qty)
                        if _grant <= 0:
                            continue
                        d = raw("create_buy_order", {"item_id": iid, "quantity": _grant, "price_each": np}, group="spacemolt_market")
                        time.sleep(TICK)
                        if "error" not in d and int(_grant) > 0 and int(np) > 0:
                            _book_escrow(DATA, pilot, "locked", -int(_grant) * int(np))
                        say("buy_create %d %s @ %d cr%s" % (_grant, iid, np, " ERR" if "error" in d else ""))
                        acted += 1
                    elif kind_a == "mm_buy_create":
                        _, iid, qty, np = act
                        if int(qty) <= 0 or int(np) <= 0:
                            continue
                        d = raw("create_buy_order", {"item_id": iid, "quantity": int(qty), "price_each": int(np)}, group="spacemolt_market")
                        time.sleep(TICK)
                        if "error" not in d:
                            _book_escrow(DATA, pilot, "locked", -int(qty) * int(np))
                        say("mm_buy_create %d %s @ %d cr%s" % (int(qty), iid, int(np), " ERR" if "error" in d else ""))
                        acted += 1
                if any(a[0] in ("buy_create", "mm_buy_create", "buy_cancel", "buy_modify", "sell_create", "sell_modify", "sell_bid") for a in acts):
                    try:
                        _ord_after = own_orders_at()
                        sync_fleet_buys(DATA, pilot, base_id, _ord_after, skip_fill_oids=cancelled_oids, book_fills=True)
                        sync_fleet_sells(DATA, pilot, base_id, _ord_after, ttl_s=_ledger_ttl)
                    except Exception:
                        pass
                else:
                    try:
                        # was sync_fleet_sells(..., own_orders): an unbound name, the NameError was swallowed and the
                        # ledger of a desk without actions was never refreshed (it aged out after 6 h).
                        sync_fleet_sells(DATA, pilot, base_id, orders_resp, ttl_s=_ledger_ttl)
                    except Exception:
                        pass
                # Keep the record of our listings at other stations true: view_orders reads them remotely (a query).
                try:
                    _rs_m = float((policy.get("sell") or {}).get("remote_sync_minutes") if (policy.get("sell") or {}).get("remote_sync_minutes") is not None else 60)
                    if _rs_m > 0 and (until - time.time()) > 60 and not stop_requested():
                        _now_rs = time.time()
                        _away = set()
                        for _fn_rs in ("bursar_sells.json", "bursar_buys.json"):
                            _d_rs = read_json(DATA / "fleet" / _fn_rs, {})
                            for _b_rs, _r_rs in ((((_d_rs.get("entries") or {}) if isinstance(_d_rs, dict) else {}).get(pilot) or {}).items()):
                                if str(_b_rs) != str(base_id) and isinstance(_r_rs, dict) and (_now_rs - float(_r_rs.get("at") or 0)) >= _rs_m * 60.0:
                                    _away.add(str(_b_rs))
                        for _b_rs in sorted(_away)[:4]:
                            _rows_rs = own_orders_at(_b_rs)
                            sync_fleet_sells(DATA, pilot, _b_rs, _rows_rs, ttl_s=_ledger_ttl)
                            sync_fleet_buys(DATA, pilot, _b_rs, _rows_rs)
                except Exception:
                    pass
                # The fuel trickle at lockbox bases: the desk's own strategic stock goes into faction storage, then our own gas
                # there is cracked into fuel cells while the base holds fewer than craft.fuel_trickle_base_target (fuel_trickle).
                if (policy.get("craft") or {}).get("enabled", False) and (until - time.time()) > 60 and not stop_requested() and base_id in _bursar_active_lockboxes(DATA) and _bursar_can_withdraw_faction(DATA, pilot):
                    try:
                        _tot_fc = 0
                        _db_fc = DATA / "store" / "read.db"
                        if _db_fc.exists():
                            _c_fc = sqlite3.connect("file:%s?mode=ro&immutable=1" % _db_fc, uri=True)
                            try:
                                _r_fc = _c_fc.execute("SELECT COALESCE(SUM(units), 0) FROM faction_storage WHERE item='fuel_cell'").fetchone()
                                _tot_fc = int(_r_fc[0] or 0) if _r_fc else 0
                            finally:
                                _c_fc.close()
                        _st_fc = get_stored(base_id)
                        # Auto-flush personal Trader strategic supply reserves into local Faction Lockbox (fuel_cell, circuit_board, steel_plate, hull_patch!)
                        for _strat_i, _strat_min in (("fuel_cell", 20), ("circuit_board", 10), ("steel_plate", 20), ("hull_patch", 10)):
                            _self_q = int(_st_fc.get(_strat_i) or 0)
                            if _self_q >= _strat_min:
                                _flush_q = min(120, _self_q)
                                raw("withdraw", {"item_id": _strat_i, "quantity": _flush_q, "target": "self"}, group="spacemolt_storage")
                                time.sleep(TICK)
                                raw("deposit", {"item_id": _strat_i, "quantity": _flush_q, "target": "faction", "source": "cargo"}, group="spacemolt_storage")
                                time.sleep(TICK)
                                say("bursar_depot_flush +%d %s self->faction @ %s" % (_flush_q, _strat_i, base_id))
                                if _strat_i == "fuel_cell":
                                    _tot_fc += _flush_q
                                _st_fc[_strat_i] = max(0, _self_q - _flush_q)
                        # The trickle itself: ONE craft command, no goods moved first (see fuel_trickle).
                        if time.time() >= _FUEL_TRICKLE_NEXT.get(pilot, 0.0):
                            _ft_made, _ft_wait = fuel_trickle(raw, body, base_id, _st_fc, policy, say=say, fleet_fc=_tot_fc)
                            _FUEL_TRICKLE_NEXT[pilot] = time.time() + _ft_wait
                    except Exception as _fte:
                        say("bursar_fuel_trickle err: %s: %s" % (type(_fte).__name__, str(_fte)[:100]))

                # Adaptive zero-fuel Logistics/Supply crafting at Lockbox hubs (open needs + station/outpost deficits -> faction storage!)
                if (policy.get("craft") or {}).get("enabled", False) and (until - time.time()) > 60 and not stop_requested() and base_id in _bursar_active_lockboxes(DATA) and _bursar_can_withdraw_faction(DATA, pilot):
                    try:
                        import craft_net as _cn_l
                        _lpol = dict(_cn_l.read_json(REPO / "game" / "craft-policy.json", {}) or {})
                        _lpol["max_runs_per_cycle"] = min(20, int((policy.get("craft") or {}).get("max_runs_per_poll") or 20))
                        _lw = _cn_l.load_craft_world(DATA, REPO, _lpol)
                        _st_l = get_stored(base_id)
                        _fd_l = body(raw("view", {"station_id": base_id, "target": "faction"}, group="spacemolt_storage"))
                        _fm_l = {str(_fr["item_id"]): int(_fr.get("quantity") or 0) for _fr in (_fd_l.get("items") or _fd_l.get("storage") or []) if isinstance(_fr, dict) and _fr.get("item_id")}
                        _comb_l = dict(_st_l)
                        for _fi, _fq in _fm_l.items():
                            if _fq > 0:
                                _comb_l[_fi] = _comb_l.get(_fi, 0) + _fq
                        _ljob = _cn_l.pick_craft_job("Logistics", base_id, _comb_l, get_credits(), _lw, _lpol)
                        if _ljob and not _ljob.get("buys"):
                            _lr_id = str(_ljob["recipe"])
                            _lo_id = str(_ljob["makes"])
                            _lq = max(1, int(_ljob["runs"]) * max(1, int(_ljob.get("per_run") or 1)))
                            _ldry = raw("craft", {"recipe_id": _lr_id, "quantity": _lq, "deliver_to": "storage", "dry_run": True}, group="spacemolt")
                            _lerr = str(_ldry.get("error") or "") if isinstance(_ldry, dict) else ""
                            if not any(w in _lerr.lower() for w in ("skill", "facility", "unlock", "unknown recipe", "not found", "cannot_craft")):
                                _lrec = (_lw.get("recipes") or {}).get(_lr_id) or {}
                                _lpulled = True
                                for _in_i, _in_u in (_lrec.get("inputs") or ()):
                                    _need_u = int(_in_u) * int(_ljob["runs"])
                                    _short_u = max(0, _need_u - int(_st_l.get(_in_i) or 0))
                                    if _short_u > 0:
                                        _wd = raw("withdraw", {"item_id": _in_i, "quantity": _short_u, "target": "faction"}, group="spacemolt_storage")
                                        time.sleep(TICK)
                                        if isinstance(_wd, dict) and _wd.get("error"):
                                            _lpulled = False
                                            break
                                        raw("deposit", {"item_id": _in_i, "quantity": _short_u, "target": "self", "source": "cargo"}, group="spacemolt_storage")
                                        time.sleep(TICK)
                                if _lpulled:
                                    _lrc = raw("craft", {"recipe_id": _lr_id, "quantity": _lq, "deliver_to": "storage"}, group="spacemolt")
                                    time.sleep(TICK)
                                    if isinstance(_lrc, dict) and not _lrc.get("error"):
                                        raw("withdraw", {"item_id": _lo_id, "quantity": _lq, "target": "self"}, group="spacemolt_storage")
                                        time.sleep(TICK)
                                        raw("deposit", {"item_id": _lo_id, "quantity": _lq, "target": "faction", "source": "cargo"}, group="spacemolt_storage")
                                        time.sleep(TICK)
                                        say("bursar_supply_craft +%dx %s (%s) -> faction @ %s" % (_lq, _lo_id, _lr_id, base_id))
                                        notes.append("crafted %dx %s" % (_lq, _lo_id))
                    except Exception:
                        pass

                # Zero-fuel docked commercial crafting + IMMEDIATE live-bid cash conversion (Suggi directive)
                craft_cfg = policy.get("craft") or {}
                _max_c_cycles = max(1, int(craft_cfg.get("cycles_per_poll") or 3))
                _skip_craft_recipes = set()
                for _c_iter in range(_max_c_cycles):
                    if not (craft_cfg.get("enabled", False) and (until - time.time()) > 45 and not stop_requested()):
                        break
                    try:
                        _cr_now = get_credits()
                        _min_k = int(policy.get("min_cash_keep") or 20000)
                        if True:
                            import craft_net as _cn
                            _cpol = dict(_cn.read_json(REPO / "game" / "craft-policy.json", {}) or {})
                            _cpol["max_runs_per_cycle"] = int(craft_cfg.get("max_runs_per_poll") or 20)
                            _mbs_raw = craft_cfg.get("max_buy_spend_cr")
                            _cpol["max_buy_spend_per_cycle_cr"] = int(_mbs_raw) if _mbs_raw is not None else 50000
                            _cpol["min_wallet_keep_cr"] = _min_k
                            _tc = dict(_cpol.get("trade") or {})
                            _tc["min_margin_pct"] = float(craft_cfg.get("min_margin_pct") or _tc.get("min_margin_pct") or 0.15)
                            _tc["min_profit_cr"] = int(craft_cfg.get("min_profit_cr") or _tc.get("min_profit_cr") or 50)
                            _cpol["trade"] = _tc
                            _cw = _cn.load_craft_world(DATA, REPO, _cpol)
                            _st_now = get_stored(base_id)
                            # Also expose non-reserved Faction Lockbox inputs at this hub for high-margin crafting!
                            _fac_in_map = {}
                            if base_id in _bursar_active_lockboxes(DATA) and _bursar_can_withdraw_faction(DATA, pilot):
                                _fd_c = body(raw("view", {"station_id": base_id, "target": "faction"}, group="spacemolt_storage"))
                                for _fr in (_fd_c.get("items") or _fd_c.get("storage") or []):
                                    if isinstance(_fr, dict) and _fr.get("item_id"):
                                        _fi, _fq = str(_fr["item_id"]), int(_fr.get("quantity") or 0)
                                        if _fq > 0 and _fi not in reserved and _fi not in PROTECTED_ITEMS:
                                            _fac_in_map[_fi] = _fac_in_map.get(_fi, 0) + _fq
                            _combined_st = dict(_st_now)
                            for _fi, _fq in _fac_in_map.items():
                                _combined_st[_fi] = _combined_st.get(_fi, 0) + _fq
                            _job = _cn.pick_craft_job("Trade", base_id, _combined_st, _cr_now, _cw, _cpol, skip_recipes=_skip_craft_recipes)
                            if not _job:
                                break
                            if _job:
                                _rec_id = str(_job["recipe"])
                                _out_id = str(_job["makes"])
                                _craft_qty = max(1, int(_job["runs"]) * max(1, int(_job.get("per_run") or 1)))
                                # Pre-check craftability (skills/facility/fee) BEFORE spending a single credit on inputs!
                                _dry_req = {"recipe_id": _rec_id, "quantity": _craft_qty, "deliver_to": "storage", "dry_run": True}
                                _dry_res = raw("craft", _dry_req, group="spacemolt")
                                _dry_err = str(_dry_res.get("error") or "") if isinstance(_dry_res, dict) else ""
                                _skill_blk = any(w in _dry_err.lower() for w in ("skill", "facility", "unlock", "unknown recipe", "not found"))
                                if _skill_blk:
                                    _skip_craft_recipes.add(_rec_id)
                                else:
                                    # 1. Pull any needed inputs that sit in Faction Lockbox into self storage first
                                    _rec_def = (_cw.get("recipes") or {}).get(_rec_id) or {}
                                    for _in_i, _in_u in (_rec_def.get("inputs") or ()):
                                        _need_i = int(_in_u) * int(_job["runs"])
                                        _have_self = int(_st_now.get(_in_i, 0))
                                        _pull_f = min(max(0, _need_i - _have_self), int(_fac_in_map.get(_in_i, 0)))
                                        if _pull_f > 0:
                                            _rwf = raw("withdraw", {"item_id": _in_i, "quantity": _pull_f, "target": "faction"}, group="spacemolt_storage")
                                            time.sleep(TICK)
                                            if "error" not in _rwf:
                                                raw("deposit", {"item_id": _in_i, "quantity": _pull_f, "target": "self", "source": "cargo"}, group="spacemolt_storage")
                                                time.sleep(TICK)
                                    # 2. Buy remaining shortfall inputs only if quote clears live margin
                                    _ok_buy = True
                                    for _bi, _bq, _bp in (_job.get("buys") or ()):
                                        _q_chk = body(raw("estimate_market_order", {"item_id": _bi, "quantity": int(_bq), "side": "buy"}, group="spacemolt_market"))
                                        _est_u = float(_q_chk.get("average_price") or _q_chk.get("avg_price") or _bp)
                                        if _est_u > _bp * 1.15:
                                            _ok_buy = False
                                            break
                                        _rb = raw("buy", {"item_id": _bi, "quantity": int(_bq), "auto_list": False}, group="spacemolt")
                                        time.sleep(TICK)
                                        if "error" in _rb:
                                            _ok_buy = False
                                            break
                                        # Deposit bought inputs into storage so craft finds them cleanly
                                        _hc_in = get_cargo().get(_bi, 0)
                                        if _hc_in > 0:
                                            raw("deposit", {"item_id": _bi, "quantity": _hc_in, "target": "self", "source": "cargo"}, group="spacemolt_storage")
                                            time.sleep(TICK)
                                    # 3. Execute craft via verified spacemolt:craft action!
                                    if _ok_buy:
                                        _rc = raw("craft", {"recipe_id": _rec_id, "quantity": _craft_qty, "deliver_to": "storage"}, group="spacemolt")
                                        time.sleep(TICK)
                                        if "error" not in _rc:
                                            say("bursar_craft %dx %s (%s, est +%d cr)" % (_craft_qty, _out_id, _rec_id, int(_job.get("est_profit") or 0)))
                                            notes.append("crafted %dx %s (bursar)" % (_craft_qty, _out_id))
                                            acted += 1
                                            # 4. IMMEDIATE cash conversion: hit local live bid right now, else post undercut sell_order!
                                            _loc_bid = int(_job.get("local_bid") or 0)
                                            if _loc_bid >= 5:
                                                _rw_o = raw("withdraw", {"item_id": _out_id, "quantity": _craft_qty, "target": "self"}, group="spacemolt_storage")
                                                time.sleep(TICK)
                                                if "error" not in _rw_o:
                                                    _rs_o = raw("sell", {"item_id": _out_id, "quantity": _craft_qty}, group="spacemolt")
                                                    time.sleep(TICK)
                                                    say("bursar_craft_sell %dx %s @ ~%d cr%s" % (_craft_qty, _out_id, _loc_bid, " ERR" if "error" in _rs_o else ""))
                                            else:
                                                _sell_p = max(5, int(_job.get("sell_price") or 0))
                                                if _sell_p >= 5:
                                                    raw("create_sell_order", {"item_id": _out_id, "quantity": _craft_qty, "price_each": _sell_p}, group="spacemolt_market")
                                                    time.sleep(TICK)
                                        else:
                                            _skip_craft_recipes.add(_rec_id)
                                            say("bursar_craft skip %s: %s" % (_rec_id, str(_rc.get("error") or "")[:80]))
                    except Exception as _ce:
                        say("bursar_craft err: %s: %s" % (type(_ce).__name__, str(_ce)[:100]))
            except SystemExit:
                raise
            except Exception as err:
                say("poll error: %s: %s" % (type(err).__name__, str(err)[:120]))
                notes.append("poll err: %s" % type(err).__name__)
            rem = until - time.time()
            if rem <= 15:
                break
            nap_end = min(until, time.time() + poll_s)
            while time.time() < nap_end and not stop_requested():
                time.sleep(min(20.0, max(1.0, nap_end - time.time())))
                try:
                    os.utime(order_path)
                except OSError:
                    pass
        notes.append("actions=%d" % acted)
        return 0
    finally:
        cleanup()


if __name__ == "__main__":
    sys.exit(main())
