#!/usr/bin/env python3
"""census_net.py -- Dynamic whole-map Intelligence AutoNet for 7A Covert Recon & 7B Deep-Core Surveyors.

WHAT:
  Replaces hardcoded static census routes with a live, self-adapting whole-map staleness
  scheduler covering 100% of non-stronghold systems in `read.db:systems` (currently 512/521;
  automatically discovers any new systems added by SpaceMolt patches with zero manual edits).

  Features:
    - Equal whole-map freshness across all 4 galactic quadrants (EN, ES, WN, WS) and all 5 empires.
    - Never-scanned rim systems get immediate top priority until 100% of the map is covered.
    - Wing specialization (manifest wings):
        * 7A. Covert Recon: prioritizes never-scanned frontier/rim systems, rival hub systems
          (arneb, dheneb, lhs_1140, plus any system hosting a player station in read.db:stations),
          and balancing the stalest quadrant.
        * 7B. Deep-Core Surveyors: prioritizes resource-belt & wildlife-herd systems so Miners
          and Military always have <4h fresh scarce-ore (<3%) and Tier-S herd intelligence.
    - Atomic claim deconfliction in `data/fleet/census_claims.json` (1 scout per system).
    - Fuel-safe reachability pre-check via `fuelplan.can_reach_with_refuels` + multi-leg chaining
      via proven `census.py <pilot> <system> --stay --route <route_id>`.
    - Pure stdlib, 7-bit ASCII only.

Usage:
  python3 -I -B game/fleet/census_net.py <pilot> [--minutes 35] [--policy game/census-policy.json] [--route census-network] [--dry-run]
"""

import argparse
import fcntl
import heapq
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections import deque
import calendar
from pathlib import Path

FLEET = Path(__file__).resolve().parent
REPO = FLEET.parent.parent
DATA_DEFAULT = Path(os.environ.get("COLLECTIVE_DATA") or "/srv/collective/data")
POLICY_DEFAULT = REPO / "game" / "census-policy.json"

sys.path.insert(0, str(FLEET))
import fuelplan as _fp
import worldcache as _wc
import scoutcache as _sc


def _survey_meta_cache():
    """Process-wide {(path, mtime, size): (has_survey, scan_t)} shared by every scout thread."""
    d = _wc.__dict__
    c = d.get("_census_survey_meta")
    if c is None:
        c = d.setdefault("_census_survey_meta", {})
    return c


def _ship_file_name(pilot):
    return (re.sub(r"[^A-Za-z0-9_.-]", "_", str(pilot or ""))[:60] or "pilot") + ".json"


def _has_survey_scanner(ship_doc):
    mods = (ship_doc or {}).get("modules") or []
    for m in mods:
        tid = str((m.get("type") or m.get("type_id") or m.get("id") or m.get("name") or "") if isinstance(m, dict) else m).lower().replace(" ", "_")
        if "survey_scanner" in tid or "anomaly_detector" in tid:
            return True
    return False


def _parse_iso_ts(val):
    s = str(val or "").strip()
    if len(s) >= 19 and s[4] == "-" and s[10] in ("T", " "):
        try:
            return float(calendar.timegm(time.strptime(s[:19], "%Y-%m-%d" + s[10] + "%H:%M:%S")))
        except ValueError:
            return 0.0
    return 0.0


DEFAULT_POLICY = {
    "enabled": True,
    "allow_strongholds": False,
    "target_fresh_hours": 0.50,
    "min_rescan_minutes": 10.0,
    "claim_ttl_s": 1800,
    "chain_legs": 25,
    "chain_jumps": 3,
    "hop_decay": 0.30,
    "peer_avoid_hops": 2,
    "peer_repulsion_mult": 0.45,
    "scan_enroute": True,
    "max_enroute_waypoints": 4,
    "never_scanned_bonus": 100000.0,
    "rival_hub_systems": [
        "arneb", "dheneb", "lhs_1140", "zosma", "cloverfield", "beid", "antares", "segin",
    ],
    "exclude_systems": [],
    "rest_seconds_when_empty": 5,
}


def read_json(path, fallback):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback


def write_json(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".%d.tmp" % os.getpid())
    tmp.write_text(json.dumps(obj, indent=1, sort_keys=True) + "\n", encoding="ascii")
    os.replace(tmp, p)


def load_policy(policy_path=None):
    p = Path(policy_path) if policy_path else POLICY_DEFAULT
    if not p.is_absolute():
        p = REPO / p
    raw = read_json(p, {})
    pol = dict(DEFAULT_POLICY)
    if isinstance(raw, dict):
        pol.update(raw)
    return pol


def _quadrant(x, y):
    return ("W" if float(x or 0.0) < 0.0 else "E") + ("S" if float(y or 0.0) < 0.0 else "N")


def _pilot_wing(pilot, repo_root=REPO):
    def _load():
        try:
            import upgrades as _upg
            return dict(_upg._load_manifest_wings(str(repo_root)) or {})
        except Exception:
            return {}
    try:
        wmap = _sc.swr(("census_wings", str(repo_root)), 600.0, _load)
        return str(wmap.get(pilot) or "")
    except Exception:
        return ""


def _load_census_world(data_dir, policy, now_t=None):
    """Load galaxy graph, system metadata, refuel stations, last-scanned times, fields/herds/rival hubs."""
    now_t = time.time() if now_t is None else float(now_t)
    db_p = Path(data_dir) / "store" / "read.db"
    # Keyed WITHOUT read.db's signature: the store republishes read.db every ~90 s, and keying on it made every
    # scout thread queue behind one GIL-starved rebuild (2026-11-29). scoutcache serves the stale copy meanwhile.
    ck = ("census_world", str(data_dir), bool(policy.get("allow_strongholds", False)))

    def _build():
        systems = {}
        adj = {}
        refuel_sys = set()
        field_t = {}
        herd_sys = set()
        rival_station_sys = set()
        battle_sys = set()
        pirate_raided_sys = set()
        if db_p.is_file():
            con = _wc.ro_db(db_p, timeout=3.0)
            try:
                tbls = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "systems" in tbls:
                    for sid, emp, sh, x, y in con.execute(
                        "SELECT id, COALESCE(empire,''), COALESCE(stronghold,0), COALESCE(x,0), COALESCE(y,0) FROM systems"
                    ).fetchall():
                        s = str(sid or "")
                        if s:
                            systems[s] = {
                                "id": s,
                                "empire": str(emp or ""),
                                "stronghold": int(sh or 0),
                                "quad": _quadrant(x, y),
                            }
                if "lanes" in tbls:
                    for a, b in con.execute("SELECT a, b FROM lanes").fetchall():
                        sa, sb = str(a or ""), str(b or "")
                        if sa and sb:
                            adj.setdefault(sa, set()).add(sb)
                            adj.setdefault(sb, set()).add(sa)
                _dry_sys = set()
                try:
                    _tdp = Path(data_dir) / "fleet" / "tug_dry.json"
                    if _tdp.is_file():
                        _td = json.loads(_tdp.read_text(encoding="utf-8"))
                        if isinstance(_td, dict):
                            for _rec in _td.values():
                                if isinstance(_rec, dict) and _rec.get("system"):
                                    _dry_sys.add(str(_rec["system"]))
                except (OSError, ValueError):
                    pass
                _wrecked_sys = set()
                if "stations" in tbls:
                    for s, svcs, wrk, cond, emp, tag in con.execute(
                        "SELECT system, COALESCE(services,''), COALESCE(wrecked,0), LOWER(COALESCE(condition,'')), COALESCE(empire,''), COALESCE(tag,'') FROM stations WHERE system IS NOT NULL"
                    ).fetchall():
                        if not s:
                            continue
                        if int(wrk or 0) != 0:
                            _wrecked_sys.add(str(s))
                            continue
                        if str(s) in _dry_sys and not emp:
                            continue
                        if emp or str(tag or "").upper() == "CLTV" or ("refuel" in str(svcs).lower() and cond == "thriving"):
                            refuel_sys.add(str(s))
                if "places" in tbls:
                    for s, b in con.execute("SELECT system, base FROM places WHERE base IS NOT NULL AND base != ''").fetchall():
                        if s and b and "_" in str(b) and str(s) not in _wrecked_sys:
                            refuel_sys.add(str(s))
                if "fields" in tbls:
                    for s, mt in con.execute("SELECT system, MAX(COALESCE(t, 0)) FROM fields GROUP BY system").fetchall():
                        if s:
                            field_t[str(s)] = float(mt or 0.0)
                if "herds" in tbls:
                    for (s,) in con.execute("SELECT DISTINCT system FROM herds WHERE system IS NOT NULL").fetchall():
                        if s:
                            herd_sys.add(str(s))
                if "stations" in tbls:
                    for s, tag in con.execute("SELECT system, COALESCE(tag,'') FROM stations WHERE system IS NOT NULL").fetchall():
                        if s and tag and str(tag).upper() != "CLTV":
                            rival_station_sys.add(str(s))
                if "public_battles" in tbls:
                    b_cut = now_t - 14400.0
                    p_cut = now_t - 7200.0
                    for s, cat, bt in con.execute("SELECT system, COALESCE(category,''), COALESCE(t,0) FROM public_battles WHERE system IS NOT NULL AND t >= ?", (b_cut,)).fetchall():
                        if s:
                            battle_sys.add(str(s))
                            if str(cat).lower() == "pirate" and float(bt or 0) >= p_cut:
                                pirate_raided_sys.add(str(s))
            finally:
                con.close()
        return {
            "systems": systems,
            "adj": {k: sorted(v) for k, v in adj.items()},
            "adj_sets": {k: set(v) for k, v in adj.items()},
            "refuel_sys": refuel_sys,
            "field_t": field_t,
            "herd_sys": herd_sys,
            "rival_station_sys": rival_station_sys,
            "battle_sys": battle_sys,
            "pirate_raided_sys": pirate_raided_sys,
        }

    base = _sc.swr(ck, float(policy.get("world_refresh_s") or 90.0), _build)
    # Overlay scouting/<sys>.json read_at (never mtime: miners rewrite POIs) + survey flags, swept by ONE shared
    # background thread every few seconds instead of 499 stats per scout per leg, then our own just-read systems.
    ov_last, ov_survey = _sc.swr(("census_overlay", str(data_dir)), float(policy.get("overlay_refresh_s") or 15.0),
                                 lambda: _scan_scouting_dir(data_dir))
    last_t = dict(base["field_t"])
    for sid, scan_t in ov_last.items():
        if scan_t > last_t.get(sid, 0.0):
            last_t[sid] = scan_t
    for sid, scan_t in _sc.recent_scans(data_dir).items():
        if scan_t > last_t.get(sid, 0.0):
            last_t[sid] = scan_t
    out = dict(base)
    out["last_t"] = last_t
    out["survey_t"] = dict(ov_survey)
    return out


def _scan_scouting_dir(data_dir):
    """({system: read_at epoch}, {system: read_at of a surveyed read}) from data/scouting/*.json."""
    scout_dir = Path(data_dir) / "scouting"
    meta = _survey_meta_cache()
    last_t, survey_t = {}, {}
    if not scout_dir.is_dir():
        return last_t, survey_t
    try:
        for ent in os.scandir(scout_dir):
            if not ent.name.endswith(".json"):
                continue
            sid = ent.name[:-5]
            try:
                st = ent.stat()
            except OSError:
                continue
            mt = float(st.st_mtime)
            ck_s = (ent.path, mt, st.st_size)
            cached_meta = meta.get(ck_s)
            if cached_meta is None:
                has_sv = False
                scan_t = mt
                try:
                    txt = Path(ent.path).read_text(encoding="utf-8", errors="ignore")
                    has_sv = ('"survey":' in txt or '"survey" :' in txt)
                    idx = txt.find('"read_at"')
                    if idx != -1:
                        sub = txt[idx:idx + 48]
                        q1 = sub.find(":", 9)
                        if q1 != -1:
                            q2 = sub.find('"', q1)
                            q3 = sub.find('"', q2 + 1) if q2 != -1 else -1
                            if q2 != -1 and q3 != -1:
                                pt = _parse_iso_ts(sub[q2 + 1:q3])
                                if pt > 0.0:
                                    scan_t = pt
                except OSError:
                    pass
                if len(meta) > 4000:
                    meta.clear()
                cached_meta = (has_sv, scan_t)
                meta[ck_s] = cached_meta
            has_sv, scan_t = cached_meta
            last_t[sid] = scan_t
            if has_sv:
                survey_t[sid] = scan_t
    except OSError:
        pass
    return last_t, survey_t


def _bfs_hops(adj, start, avoid=None):
    if not start or start not in adj:
        return {}
    avoid = avoid or set()
    dist = {start: 0}
    q = deque([start])
    while q:
        u = q.popleft()
        d = dist[u]
        for v in adj.get(u, ()):
            if v not in dist and v not in avoid:
                dist[v] = d + 1
                q.append(v)
    return dist


def _peer_near_systems(adj, peer_roots, max_hops, avoid=None):
    """Return set of systems within `max_hops` of any active peer scout target (Voronoi spatial spread)."""
    if not peer_roots or max_hops <= 0:
        return set()
    avoid = avoid or set()
    dist = {}
    q = deque()
    for r in peer_roots:
        if r and r in adj and r not in avoid and r not in dist:
            dist[r] = 0
            q.append(r)
    while q:
        u = q.popleft()
        d = dist[u]
        if d >= max_hops:
            continue
        for v in adj.get(u, ()):
            if v not in dist and v not in avoid:
                dist[v] = d + 1
                q.append(v)
    return set(dist.keys())


def plan_enroute_path(adj, cur_sys, target_sys, waypoint_scores, avoid=None, max_waypoints=4):
    """Return ordered list of up to `max_waypoints` eligible intermediate systems along a shortest path cur->target."""
    if not cur_sys or not target_sys or cur_sys == target_sys or cur_sys not in adj or max_waypoints <= 0:
        return []
    avoid = avoid or set()
    dist = {cur_sys: 0}
    parents = {}
    q = deque([cur_sys])
    while q:
        u = q.popleft()
        d = dist[u]
        if target_sys in dist and d >= dist[target_sys]:
            continue
        for v in adj.get(u, ()):
            if v in avoid:
                continue
            if v not in dist:
                dist[v] = d + 1
                parents[v] = [u]
                q.append(v)
            elif dist[v] == d + 1:
                parents[v].append(u)
    if target_sys not in dist or dist[target_sys] <= 1:
        return []
    order = sorted((d, s) for s, d in dist.items() if d <= dist[target_sys])
    best_dp = {cur_sys: (0, 0.0, None)}
    for d, node in order:
        if node == cur_sys:
            continue
        best_p = None
        w_val = float(waypoint_scores.get(node, 0.0)) if node != target_sys else 0.0
        w_cnt = 1 if (node != target_sys and w_val > 0.0) else 0
        for p in parents.get(node, ()):
            if p not in best_dp:
                continue
            pc, ps, _ = best_dp[p]
            cand = (pc + w_cnt, ps + w_val, p)
            if best_p is None or (cand[0], cand[1]) > (best_p[0], best_p[1]):
                best_p = cand
        if best_p is not None:
            best_dp[node] = best_p
    if target_sys not in best_dp:
        return []
    path = []
    cur = target_sys
    while cur is not None and cur != cur_sys:
        path.append(cur)
        cur = best_dp[cur][2]
    path.reverse()
    intermediates = [s for s in path[:-1] if waypoint_scores.get(s, 0.0) > 0.0]
    if len(intermediates) <= max_waypoints:
        return intermediates
    ranked = sorted(range(len(intermediates)), key=lambda i: (-waypoint_scores[intermediates[i]], i))[:max_waypoints]
    return [intermediates[i] for i in sorted(ranked)]


def _load_pilot_ship(data_dir, pilot):
    sdir = Path(data_dir) / "fleet" / "ships"
    for fname in (_ship_file_name(pilot), "%s.json" % pilot):
        doc = read_json(sdir / fname, None)
        if isinstance(doc, dict) and doc.get("system"):
            return doc
    fl = read_json(Path(data_dir) / "fleet" / "fleet.json", {})
    for s in (fl.get("ships") or []):
        if isinstance(s, dict) and s.get("name") == pilot:
            return s
    return {}


def _busy_order_systems_raw(data_dir):
    busy = set()
    odir = Path(data_dir) / "fleet" / "orders"
    if not odir.is_dir():
        return busy
    try:
        for ent in os.scandir(odir):
            if not ent.name.endswith(".json"):
                continue
            d = read_json(ent.path, {})
            what = str(d.get("what") or "")
            if what.startswith("census "):
                parts = what.split()
                if len(parts) >= 2:
                    busy.add(parts[1])
    except OSError:
        pass
    return busy


def _busy_order_systems(data_dir):
    """Systems named by other pilots' standalone `census <sys>` orders (shared 20 s cache: was ~490 file reads
    per scout per leg inside the GIL-saturated runhost)."""
    try:
        return set(_sc.swr(("census_busy_orders", str(data_dir)), 20.0,
                           lambda: frozenset(_busy_order_systems_raw(data_dir))))
    except Exception:
        return _busy_order_systems_raw(data_dir)


def _read_claims(claims_path, pilot, now_t, ttl_s):
    """Live claims of OTHER pilots (expired ones and this pilot's own dropped)."""
    raw = read_json(claims_path, {})
    claims = raw.get("claims") if isinstance(raw, dict) and isinstance(raw.get("claims"), dict) else (raw if isinstance(raw, dict) else {})
    cleaned = {}
    for sid, rec in claims.items():
        if not isinstance(rec, dict):
            continue
        at_t = float(rec.get("at") or 0.0)
        if (now_t - at_t) < ttl_s and rec.get("pilot") != pilot:
            cleaned[str(sid)] = rec
    return cleaned


def pick_and_claim_target(data_dir, pilot, policy, cur_sys=None, done=None, max_hops=None, now_t=None, dry=False, repo_root=REPO):
    """Atomically choose and claim the highest-value stale/never-scanned system for `pilot`.

    Scoring (2026-11-29, 10-minute galaxy target): staleness dominates -- (age_min ** age_exponent), doubled
    past target_fresh_hours -- and wing specialties are MULTIPLIERS (rival hubs, battlefronts, frontier, resource
    systems) instead of flat +1200..+6500 bonuses that pinned scouts on ~150 bonus systems while ~300 rotted.
    All scoring and fuel reachability run OUTSIDE the claim lock against a lock-free snapshot; the lock only
    re-reads claims and writes the winner (milliseconds)."""
    now_t = time.time() if now_t is None else float(now_t)
    done = set(done or ())
    if not policy.get("enabled", True):
        return None
    world = _load_census_world(data_dir, policy, now_t=now_t)
    systems = world["systems"]
    if not systems:
        return None

    ship_doc = _load_pilot_ship(data_dir, pilot)
    if not cur_sys:
        cur_sys = str(ship_doc.get("system") or "")
    wing = _pilot_wing(pilot, repo_root=repo_root)
    is_recon = wing.startswith("7A.")
    is_surveyor = wing.startswith("7B.")
    has_scanner = _has_survey_scanner(ship_doc)

    allow_sh = bool(policy.get("allow_strongholds", False))
    exclude = set(str(x) for x in (policy.get("exclude_systems") or []))
    strongholds = {sid for sid, meta in systems.items() if meta["stronghold"] and not allow_sh}
    avoid = strongholds | exclude

    adj = world["adj"]
    adj_sets = world.get("adj_sets") or {k: set(v) for k, v in adj.items()}
    refuel_sys = world["refuel_sys"] - avoid
    last_t = world["last_t"]
    survey_t = world.get("survey_t") or {}
    rival_hubs = set(str(x) for x in (policy.get("rival_hub_systems") or [])) | world["rival_station_sys"]
    battle_sys = world.get("battle_sys") or set()
    resource_sys = set(world["field_t"].keys()) | world["herd_sys"]
    pirate_raided = world.get("pirate_raided_sys") or set()

    # 6-hour freshness ratio per quadrant so scouts equalize coverage across EN/ES/WN/WS
    q_tot = {"EN": 0, "ES": 0, "WN": 0, "WS": 0}
    q_fresh = {"EN": 0, "ES": 0, "WN": 0, "WS": 0}
    cut_6h = now_t - 21600.0
    for sid, meta in systems.items():
        if sid in avoid:
            continue
        qd = meta["quad"]
        q_tot[qd] = q_tot.get(qd, 0) + 1
        if last_t.get(sid, 0.0) >= cut_6h:
            q_fresh[qd] = q_fresh.get(qd, 0) + 1
    q_ratio = {qd: (float(q_fresh[qd]) / float(max(1, q_tot[qd]))) for qd in q_tot}
    min_q_ratio = min(q_ratio.values()) if q_ratio else 1.0

    dists = _bfs_hops(adj, cur_sys, avoid=avoid) if cur_sys else {}
    min_rescan_s = float(policy.get("min_rescan_minutes") or 45.0) * 60.0
    surv_min_s = float(policy.get("unsurveyed_7b_min_rescan_minutes") or 15.0) * 60.0
    riv_min_s = float(policy.get("rival_hub_min_rescan_minutes") or 8.0) * 60.0
    target_fresh_h = float(policy.get("target_fresh_hours") or 4.0)
    never_bonus = float(policy.get("never_scanned_bonus") or 100000.0)
    age_exp = float(policy.get("age_exponent") or 1.25)
    stale_mult = float(policy.get("stale_multiplier") or 2.0)
    quad_w = float(policy.get("quadrant_balance_mult") if policy.get("quadrant_balance_mult") is not None else 0.25)
    rival_mult = float(policy.get("rival_hub_mult") or 1.5)
    battle_mult = float(policy.get("battlefront_mult") or 1.25)
    frontier_mult = float(policy.get("frontier_7a_mult") or 1.15)
    resource_mult = float(policy.get("resource_7b_mult") or 1.15)
    survey_mult = float(policy.get("unsurveyed_7b_mult") or 3.0)
    ttl_s = float(policy.get("claim_ttl_s") or 1800.0)
    hop_decay = float(policy.get("hop_decay") or 0.30)
    peer_hops = int(policy.get("peer_avoid_hops") if policy.get("peer_avoid_hops") is not None else 2)
    peer_mult = float(policy.get("peer_repulsion_mult") or 0.45)

    busy_orders = _busy_order_systems(data_dir)
    fdir = Path(data_dir) / "fleet"
    fdir.mkdir(parents=True, exist_ok=True)
    claims_path = fdir / "census_claims.json"
    lock_path = fdir / "census_claims.lock"

    snap = _read_claims(claims_path, pilot, now_t, ttl_s)        # lock-free: claims are written by os.replace
    peer_roots = set(snap.keys()) | busy_orders
    peer_near = _peer_near_systems(adj, peer_roots, peer_hops, avoid=avoid) if (peer_roots and peer_hops > 0) else set()

    def _age_score(lt):
        if lt <= 0.0:
            return never_bonus
        age_s = max(0.0, now_t - lt)
        sc = (age_s / 60.0) ** age_exp
        if age_s / 3600.0 >= target_fresh_h:
            sc *= stale_mult
        return sc

    cands = []
    waypoint_scores = {}
    for sid, meta in systems.items():
        if sid in avoid or sid in done or sid in snap or sid in busy_orders:
            continue
        hops = dists.get(sid) if cur_sys else 0
        if cur_sys and hops is None:
            continue
        lt = last_t.get(sid, 0.0)
        age_s = (now_t - lt) if lt > 0.0 else 1e9
        needs_survey = bool(is_surveyor and has_scanner and survey_t.get(sid, 0.0) <= 0.0)
        is_riv_priority = bool(is_recon and sid in rival_hubs)
        eff_min_s = surv_min_s if needs_survey else (riv_min_s if is_riv_priority else min_rescan_s)
        if lt > 0.0 and age_s < eff_min_s:
            continue
        mult = 1.0
        q_gap = max(0.0, (q_ratio.get(meta["quad"], 1.0) - min_q_ratio))
        if q_gap < 0.05:
            mult *= 1.0 + quad_w * max(0.0, 1.0 - q_ratio.get(meta["quad"], 1.0))
        if is_recon:
            if sid in rival_hubs:
                mult *= rival_mult
            if sid in battle_sys:
                mult *= battle_mult
            if not meta["empire"]:
                mult *= frontier_mult
        elif is_surveyor:
            if needs_survey:
                mult *= survey_mult
            if sid in resource_sys:
                mult *= resource_mult
        base_score = _age_score(lt) * mult
        if sid not in pirate_raided:
            waypoint_scores[sid] = base_score
        if max_hops is not None and hops is not None and hops > max_hops:
            continue
        if lt > 0.0 and sid in peer_near:
            base_score *= peer_mult
        eff_hops = max(0, int(hops or 0))
        cands.append((base_score / (1.0 + hop_decay * eff_hops), -eff_hops, sid, meta["quad"], lt))

    if not cands:
        relax_min = policy.get("auto_relax_min_rescan_minutes")
        if relax_min is not None:
            relax_s = max(0.0, float(relax_min) * 60.0)
            for sid, meta in systems.items():
                if sid in avoid or sid in done or sid in snap or sid in busy_orders:
                    continue
                hops = dists.get(sid) if cur_sys else 0
                if cur_sys and hops is None:
                    continue
                if max_hops is not None and hops is not None and hops > max_hops:
                    continue
                lt = last_t.get(sid, 0.0)
                age_s = (now_t - lt) if lt > 0.0 else 1e9
                if lt > 0.0 and age_s < relax_s:
                    continue
                b_sc = _age_score(lt)
                if lt > 0.0 and sid in peer_near:
                    b_sc *= peer_mult
                eff_h = max(0, int(hops or 0))
                cands.append((b_sc / (1.0 + hop_decay * eff_h), -eff_h, sid, meta["quad"], lt))
    if not cands:
        return None

    ranked = heapq.nlargest(max(4, int(policy.get("pick_candidates") or 24)), cands)

    # Fuel reachability, outside the lock. One full tank covering the hops is reachable outright (route_max_gap
    # can never exceed the hop count); only longer trips pay for the station-gap search, at most 6 of them.
    mf = float(ship_doc.get("max_fuel") or 0.0) if isinstance(ship_doc, dict) and ship_doc.get("max_fuel") else 0.0
    pj = _fp.ship_jump_cost(ship_doc) if ship_doc else 3.0
    reserve = _fp.ship_dock_reserve(ship_doc) if ship_doc else 8.0
    refuel_map = {s: True for s in refuel_sys} if refuel_sys else {}
    deep = [0]

    def _reachable(sid, hops):
        if not (cur_sys and refuel_sys and ship_doc):
            return True
        if mf > 0.0 and mf >= pj * hops + reserve:
            return True
        if deep[0] >= 6:
            return False
        deep[0] += 1
        return bool(_fp.can_reach_with_refuels(adj_sets, cur_sys, sid, refuel_map, ship=ship_doc, avoid=avoid))

    ok_list = []
    for c in ranked:
        if _reachable(c[2], -c[1]):
            ok_list.append(c)
            if len(ok_list) >= 8:
                break
    if not ok_list:
        return None

    best = None
    if dry:
        best = ok_list[0]
    else:
        with open(lock_path, "w", encoding="ascii") as lfh:
            fcntl.flock(lfh, fcntl.LOCK_EX)
            try:
                cleaned = _read_claims(claims_path, pilot, now_t, ttl_s)
                best = next((c for c in ok_list if c[2] not in cleaned), None)
                if best is not None:
                    cleaned[best[2]] = {"pilot": pilot, "at": int(now_t), "wing": wing, "quad": best[3]}
                write_json(claims_path, {"updated_at": int(now_t), "claims": cleaned})
            finally:
                fcntl.flock(lfh, fcntl.LOCK_UN)
    if best is None:
        return None
    chosen_sid = best[2]

    enroute = []
    if bool(policy.get("scan_enroute", True)) and cur_sys and chosen_sid and cur_sys != chosen_sid:
        max_wp = max(0, int(policy.get("max_enroute_waypoints") or 4))
        enroute = plan_enroute_path(adj, cur_sys, chosen_sid, waypoint_scores, avoid=avoid, max_waypoints=max_wp)
    return {
        "system": chosen_sid,
        "hops": -best[1],
        "quad": best[3],
        "never_scanned": best[4] <= 0.0,
        "age_hours": None if best[4] <= 0.0 else round((now_t - best[4]) / 3600.0, 2),
        "score": round(best[0], 1),
        "wing": wing,
        "enroute": enroute,
    }


def release_claim(data_dir, pilot, system_id=None):
    fdir = Path(data_dir) / "fleet"
    claims_path = fdir / "census_claims.json"
    lock_path = fdir / "census_claims.lock"
    if not claims_path.exists():
        return
    with open(lock_path, "w", encoding="ascii") as lfh:
        fcntl.flock(lfh, fcntl.LOCK_EX)
        try:
            raw = read_json(claims_path, {})
            claims = raw.get("claims") if isinstance(raw, dict) and isinstance(raw.get("claims"), dict) else {}
            changed = False
            for sid in list(claims.keys()):
                rec = claims.get(sid)
                if isinstance(rec, dict) and rec.get("pilot") == pilot and (system_id is None or sid == system_id):
                    claims.pop(sid, None)
                    changed = True
            if changed:
                write_json(claims_path, {"updated_at": int(time.time()), "claims": claims})
        finally:
            fcntl.flock(lfh, fcntl.LOCK_UN)


def claim_waypoint(data_dir, pilot, system_id, wing, quad, policy, now_t=None):
    """Atomically claim an intermediate en-route waypoint if still unclaimed."""
    now_t = time.time() if now_t is None else float(now_t)
    ttl_s = float(policy.get("claim_ttl_s") or 1800.0)
    if system_id in _busy_order_systems(data_dir):
        return False
    fdir = Path(data_dir) / "fleet"
    fdir.mkdir(parents=True, exist_ok=True)
    claims_path = fdir / "census_claims.json"
    lock_path = fdir / "census_claims.lock"
    with open(lock_path, "w", encoding="ascii") as lfh:
        fcntl.flock(lfh, fcntl.LOCK_EX)
        try:
            raw = read_json(claims_path, {})
            claims = raw.get("claims") if isinstance(raw, dict) and isinstance(raw.get("claims"), dict) else {}
            cleaned = {str(s): r for s, r in claims.items() if isinstance(r, dict) and (now_t - float(r.get("at") or 0.0)) < ttl_s}
            cur_rec = cleaned.get(system_id)
            if cur_rec and cur_rec.get("pilot") != pilot:
                return False
            cleaned[system_id] = {"pilot": pilot, "at": int(now_t), "wing": wing, "quad": quad, "enroute": True}
            write_json(claims_path, {"updated_at": int(now_t), "claims": cleaned})
            return True
        finally:
            fcntl.flock(lfh, fcntl.LOCK_UN)


def has_census_work(data_dir, pilot, policy_path=None):
    pol = load_policy(policy_path)
    if not pol.get("enabled", True):
        return False
    return pick_and_claim_target(data_dir, pilot, pol, dry=True) is not None


def run_pilot(pilot, minutes=35, policy_path=None, route_id="census-network", data_dir=None, dry_run=False):
    data = Path(data_dir) if data_dir else DATA_DEFAULT
    pol = load_policy(policy_path)
    if not pol.get("enabled", True):
        print("census_net: disabled in policy", flush=True)
        return 0
    deadline = time.time() + max(5, int(minutes or 35)) * 60.0
    max_legs = max(1, int(pol.get("chain_legs") or 25))
    chain_j = max(1, int(pol.get("chain_jumps") or 3))
    done = set()
    cur_sys = None
    legs = 0
    consec_fail = 0
    try:
        while legs < max_legs and (legs == 0 or (deadline - time.time()) > 120.0):
            _sdoc = _load_pilot_ship(data, pilot)
            if not dry_run and isinstance(_sdoc, dict) and _sdoc.get("fuel") is not None:
                _fnow = int(_sdoc.get("fuel") or 0)
                _cnow = int(_sdoc.get("credits") or 0) if _sdoc.get("credits") is not None else 999999
                _dk = str(_sdoc.get("docked") or _sdoc.get("docked_at") or "").strip()
                if _fnow <= 5 and _cnow < 200:
                    print("RESULT %s: census_net: stranded/broke (fuel=%s, cr=%s); waiting for wallet/tug rescue" % (pilot, _fnow, _cnow), flush=True)
                    break
                if _fnow <= 2:
                    if not _dk:
                        print("RESULT %s: census_net: stranded dry in space (fuel=%s, sys=%s); releasing for tug rescue" % (pilot, _fnow, _sdoc.get("system")), flush=True)
                        break
                    _w_ref = _load_census_world(data, pol).get("refuel_sys") or set()
                    _cur_s = str(_sdoc.get("system") or "")
                    if _cur_s and _cur_s not in _w_ref:
                        print("RESULT %s: census_net: stranded dry at non-refuelable station (fuel=%s, sys=%s); releasing early" % (pilot, _fnow, _cur_s), flush=True)
                        break
            hop_lim = (chain_j * 2) if legs == 0 else chain_j
            _t_pick = time.time()
            pick = pick_and_claim_target(data, pilot, pol, cur_sys=cur_sys, done=done, max_hops=hop_lim, dry=dry_run)
            if not pick:
                pick = pick_and_claim_target(data, pilot, pol, cur_sys=cur_sys, done=done, max_hops=None if legs == 0 else chain_j * 3, dry=dry_run)
            _t_pick = time.time() - _t_pick
            if not pick:
                if legs == 0:
                    print("RESULT %s: census_net: all reachable systems fresh (0 due)" % pilot, flush=True)
                break
            target_sys = pick["system"]
            enroute_wps = list(pick.get("enroute") or [])
            wp_str = (" via [%s]" % " -> ".join(enroute_wps)) if enroute_wps else ""
            print(
                "CENSUS_NET leg %d/%d | %s (%s) -> %s%s [quad=%s, hops=%d, age=%s, pick=%.1fs]"
                % (legs + 1, max_legs, pilot, pick["wing"] or "Intel", target_sys, wp_str, pick["quad"],
                   pick["hops"], "NEVER" if pick["never_scanned"] else ("%.1fh" % pick["age_hours"]), _t_pick),
                flush=True,
            )
            if dry_run:
                for wp in enroute_wps:
                    done.add(wp)
                    legs += 1
                done.add(target_sys)
                cur_sys = target_sys
                legs += 1
                continue

            import runhost as _rh
            env_extra = {
                "COLLECTIVE_DATA": str(data),
                "FLEET_MEMBER": os.environ.get("FLEET_MEMBER") or "dispatch",
                "FLEET_HOLD": os.environ.get("FLEET_HOLD") or ("census_net " + str(route_id)),
            }
            order_path = data / "fleet" / "orders" / (pilot + ".json")
            if not order_path.exists():
                write_json(order_path, {"pilot": pilot, "what": "census_net " + str(route_id), "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "pid": os.getpid()})
            failed = False
            for wp in enroute_wps:
                if legs >= max_legs or (deadline - time.time()) <= 90.0:
                    break
                if wp in done:
                    continue
                if not claim_waypoint(data, pilot, wp, pick["wing"] or "", pick["quad"], pol):
                    continue
                print("CENSUS_NET enroute | %s -> %s (on shortest path to %s)" % (pilot, wp, target_sys), flush=True)
                _wp_path = data / "scouting" / ("%s.json" % wp)
                _wp_before = _wp_path.stat().st_mtime if _wp_path.exists() else 0.0
                rc_wp = _rh.run_in_thread(
                    FLEET / "census.py",
                    [pilot, wp, "--stay", "--keep-flying", "--route", str(route_id), "--no-order"],
                    pilot, "census_net " + str(route_id),
                    env_extra=env_extra, caller_stdout=sys.stdout, caller_sleep=time.sleep,
                ) or 0
                if (_wp_path.stat().st_mtime if _wp_path.exists() else 0.0) > _wp_before:
                    _sc.note_scan(data, wp)
                release_claim(data, pilot, wp)
                done.add(wp)
                cur_sys = str(_load_pilot_ship(data, pilot).get("system") or wp)
                legs += 1
                if rc_wp != 0:
                    failed = True
                    break
            if failed:
                release_claim(data, pilot, target_sys)
                break

            _sc_path = data / "scouting" / ("%s.json" % target_sys)
            _mt_before = _sc_path.stat().st_mtime if _sc_path.exists() else 0.0
            rc_main = _rh.run_in_thread(
                FLEET / "census.py",
                [pilot, target_sys, "--stay", "--keep-flying", "--route", str(route_id), "--no-order"],
                pilot, "census_net " + str(route_id),
                env_extra=env_extra, caller_stdout=sys.stdout, caller_sleep=time.sleep,
            ) or 0
            release_claim(data, pilot, target_sys)
            done.add(target_sys)
            _post_ship = _load_pilot_ship(data, pilot)
            cur_sys = str(_post_ship.get("system") or target_sys)
            _mt_after = _sc_path.stat().st_mtime if _sc_path.exists() else 0.0
            if _mt_after > _mt_before:
                _sc.note_scan(data, target_sys)
            legs += 1
            if rc_main != 0:
                break
            if _mt_after <= _mt_before and cur_sys != target_sys:
                consec_fail += 1
                if consec_fail >= 2:
                    print("RESULT %s: census_net: %d consecutive unreached legs (last=%s, fuel=%s); releasing early" % (pilot, consec_fail, target_sys, _post_ship.get("fuel")), flush=True)
                    break
            else:
                consec_fail = 0
        return 0
    finally:
        if not dry_run:
            release_claim(data, pilot)
            try:
                _op = data / "fleet" / "orders" / (pilot + ".json")
                _cur = read_json(_op, {})
                if isinstance(_cur, dict) and _cur.get("what") == "census_net " + str(route_id):
                    _op.unlink()
            except OSError:
                pass


def main():
    ap = argparse.ArgumentParser(description="Dynamic whole-map Intelligence AutoNet (512/512 non-stronghold systems).")
    ap.add_argument("pilot")
    ap.add_argument("--minutes", type=int, default=35)
    ap.add_argument("--policy", default=str(POLICY_DEFAULT))
    ap.add_argument("--route", default="census-network")
    ap.add_argument("--data", default=str(DATA_DEFAULT))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(sys.argv[1:])
    return run_pilot(a.pilot, minutes=a.minutes, policy_path=a.policy, route_id=a.route, data_dir=a.data, dry_run=a.dry_run)


if __name__ == "__main__":
    sys.exit(main())
