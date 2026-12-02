"""Fuel before a flight: the chart's lanes, the stations that sell fuel, and whether a tank holds the way.

Usage: python3 -I -B fuelplan.py <from system> <to system> [<then system>] [--tank N]

The pure rules a runner asks before it sets out (requests ENT-369, Apophis: two hunters ran dry
in space on 2026-11-22 because a far hunt set out again from a station that sold no fuel):
  chart(repo)                 ({system: [lanes]}, {system: jumps from home}) from game/map/galaxy.tsv
  jumps(lanes, src, reach)    {system: lanes from src} within reach
  fuel_stations(data)         {system: (poi, base)} of the stations whose own read lists `refuel`
  nearest_fuel(lanes, src, stations, skip)   (jumps, system, poi, base) nearest src, or None
  fuel_short(tank, way)       True when tank < 1.5 a jump x way + 15 (census.py's rule)
  way(lanes, here, there, then)   jumps here -> there (-> then), or None when the chart lacks one
census.py keeps its own copies of these rules (it is a script, read whole); hunt.py reads them here.
The command line prints the way and whether a tank holds it; it sends no call."""
from collections import deque
import json
import re
import heapq
import sys
import time
from pathlib import Path

PER_JUMP, SPARE = 1.5, 15        # legacy baseline (2-arg fuel_short compatibility)
SAFE_PER_JUMP = 3.0              # realistic base fuel/jump when ship doc is available
SAFE_SPARE = 20.0                # SpaceMolt fuel guide: always plan to arrive with >= 20 fuel spare
LOW_SHARE = 0.5                  # a tank under this share of its size after a station's refuel: the station sold none
_HEX32_RE = re.compile(r'^[0-9a-f]{32}$')


def chart(repo):
    lanes, home = {}, {}
    try:
        rows = [line.rstrip('\n').split('\t') for line in open(Path(repo) / 'map' / 'galaxy.tsv', encoding='utf-8') if not line.startswith('#')]
    except OSError:
        return lanes, home
    head = rows[0] if rows else []
    for row in rows[1:]:
        cell = dict(zip(head, row))
        if cell.get('id'):
            lanes[cell['id']] = [x for x in (cell.get('lanes') or '').split(',') if x]
            home[cell['id']] = int(cell['jumps_from_home']) if str(cell.get('jumps_from_home', '')).isdigit() else None
    return lanes, home


def strongholds(repo):
    """The systems the chart flags `stronghold`: no ship of ours takes fuel at a pirate's station."""
    try:
        rows = [line.rstrip('\n').split('\t') for line in open(Path(repo) / 'map' / 'galaxy.tsv', encoding='utf-8') if not line.startswith('#')]
    except OSError:
        return set()
    head = rows[0] if rows else []
    return {cell['id'] for cell in (dict(zip(head, row)) for row in rows[1:]) if 'stronghold' in str(cell.get('flags') or '') and cell.get('id')}


def jumps(lanes, src, reach):
    dist, todo = {src: 0}, [src]
    while todo:
        here = todo.pop(0)
        if dist[here] >= reach:
            continue
        for there in lanes.get(here) or []:
            if there not in dist:
                dist[there] = dist[here] + 1
                todo.append(there)
    return dist


def is_foreign_player_station(base):
    """True when a scouting base dict belongs to a non-CLTV player/faction station (e.g. 32-hex UUID
    or non-empty owner/faction_id without CLTV tag), which can refuse docking or lack public fuel."""
    if not isinstance(base, dict):
        return False
    bid = str(base.get('id') or '').strip()
    ftag = str(base.get('faction_tag') or '').strip().upper()
    if ftag == 'CLTV':
        return False
    if base.get('faction_id') or base.get('owner') or base.get('owner_id'):
        return True
    if _HEX32_RE.match(bid.lower()):
        return True
    return False




def owned_fuel_depots(data, min_fuel=200):
    """Return {system_id: (poi_id, base_id)} for active [CLTV] outposts/stations with stocked fuel bunkers.

    Reads read.db (2ms immutable RO) first, falling back to data/empire/empire.json so unit tests
    and offline runs work identically. Automatically discovers future Outposts #4-#8 and Stations #2-#5
    the moment their faction_fuel_bunker is active and holds >= `min_fuel` units.

    A WRECKED base of ours is no depot: its services are down until it is repaired, the fuel reserve with
    them (`refuel` answers no_fuel_source). 2026-12-02: one outpost stood wrecked with 20,000 fuel behind a
    repair short of 5 circuit boards, was listed here, and scouts flew in on their last fuel and stayed.
    When read.db answered, its answer stands, also when it names no depot: the file fallback knows no
    wrecks and is for a missing store only.
    """
    out = {}
    if not data:
        return out
    dpath = Path(data)
    db = dpath / 'store' / 'read.db'
    if db.is_file():
        con = None
        try:
            import sqlite3
            con = sqlite3.connect('file:%s?mode=ro&immutable=1' % db, uri=True, timeout=2.0)
            # the public list of stations carries the wreck flag (stations.wrecked), matched by system and name
            wreck_sql = ''
            try:
                b_cols = {r[1] for r in con.execute("PRAGMA table_info(bases)").fetchall()}
                s_cols = {r[1] for r in con.execute("PRAGMA table_info(stations)").fetchall()}
                if 'name' in b_cols and {'system', 'name', 'wrecked'} <= s_cols:
                    wreck_sql = ("AND NOT EXISTS (SELECT 1 FROM stations st WHERE st.system = b.system "
                                 "AND st.name = b.name AND COALESCE(st.wrecked, 0) != 0)")
            except Exception:
                wreck_sql = ''
            rows = con.execute("""
                SELECT DISTINCT b.system, b.poi, b.base
                FROM bases b
                JOIN faction_facilities ff ON ff.base = b.base
                JOIN faction_storage fs ON fs.base = b.base
                WHERE (LOWER(COALESCE(ff.type, '')) LIKE '%%fuel_bunker%%' OR LOWER(COALESCE(ff.type, '')) IN ('refueling_dock', 'fuel_depot', 'fuel_tank_expansion'))
                  AND LOWER(COALESCE(ff.status, 'active')) = 'active'
                  AND fs.item = 'fuel'
                  AND COALESCE(fs.units, 0) >= ?
                  AND b.system IS NOT NULL AND b.system != ''
                  AND b.poi IS NOT NULL AND b.poi != ''
                  AND b.base IS NOT NULL AND b.base != ''
                  %s
            """ % wreck_sql, (int(min_fuel),)).fetchall()
            for sid, poi, base in rows:
                out.setdefault(str(sid), (str(poi), str(base)))
            return out                 # the store answered: no depot is an answer too
        except Exception:
            out = {}
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
    ep = dpath / 'empire' / 'empire.json'
    if ep.is_file():
        try:
            emp = json.loads(ep.read_text(encoding='utf-8'))
            bunkers = set()
            for fac in emp.get('facilities') or []:
                if isinstance(fac, dict) and 'fuel_bunker' in str(fac.get('type') or '').lower():
                    if str(fac.get('status') or 'active').lower() == 'active' and fac.get('base'):
                        bunkers.add(str(fac['base']))
            fuel_by_base = {}
            for row in emp.get('faction_storage') or []:
                if isinstance(row, dict) and str(row.get('item') or '') == 'fuel' and row.get('base'):
                    fuel_by_base[str(row['base'])] = int(row.get('units') or row.get('quantity') or 0)
            for b in emp.get('bases') or []:
                if not isinstance(b, dict):
                    continue
                bid = str(b.get('base') or b.get('id') or '')
                sid = str(b.get('system') or '')
                poi = str(b.get('poi') or '')
                if bid and sid and poi and bid in bunkers and fuel_by_base.get(bid, 0) >= int(min_fuel):
                    out.setdefault(sid, (poi, bid))
        except (OSError, ValueError, AttributeError):
            pass
    return out




def _load_denied_bases(data):
    """Return set of base_ids currently cached in data/fleet/denied_stations.json (fresh TTL)."""
    out = set()
    if not data:
        return out
    p = Path(data) / 'fleet' / 'denied_stations.json'
    if not p.is_file():
        return out
    try:
        doc = json.loads(p.read_text(encoding='utf-8'))
        now = time.time()
        if isinstance(doc, dict):
            entries = doc.get('bases') if isinstance(doc.get('bases'), dict) else doc
            for bid, val in entries.items():
                if isinstance(val, (int, float)):
                    if now - float(val) < 43200:
                        out.add(str(bid))
                elif isinstance(val, dict):
                    at = float(val.get('at') or val.get('t') or 0)
                    if at <= 0 or (now - at) < 43200:
                        out.add(str(bid))
                elif val:
                    out.add(str(bid))
    except (OSError, ValueError):
        pass
    return out


def cheap_public_fuel_depots(data, max_price=3, min_fuel=1500):
    """Return {system_id: (poi_id, base_id)} for verified public-access stocked stations charging <= max_price cr/u.

    NPC stations charge 12 cr/u; verified 1-3 cr/u public stations with >=1,500 fuel cut fleet fuel opex
    by 75-92% and unlock deep outer-rim refueling without risking dry traps or dock denials.

    Verified means the station's telemetry lists the service `refuel`: the price and the tank are its owner's
    settings and stay on show while the service itself is down (a struggling station drops services). On
    2026-12-02 two such stations, 1 and 2 cr/u with full tanks and no refuel service, drew eight scouts that
    arrived low, took on nothing and asked again every minute (182 of the 186 census runs not flown in an
    hour). A station whose services were never read is not verified either.
    """
    out = {}
    if not data:
        return out
    dpath = Path(data)
    db = dpath / 'store' / 'read.db'
    if not db.is_file():
        return out
    denied = _load_denied_bases(data)
    con = None
    try:
        import sqlite3
        con = sqlite3.connect('file:%s?mode=ro&immutable=1' % db, uri=True, timeout=2.0)
        rows = con.execute("""
            SELECT st.system, p.poi, st.base, st.refuel_price_each, COALESCE(st.fuel, 0), COALESCE(st.services, '')
            FROM station_telemetry st
            JOIN places p ON p.base = st.base
            LEFT JOIN systems s ON s.id = st.system
            WHERE COALESCE(st.public_access, 0) = 1
              AND COALESCE(st.is_own, 0) = 0
              AND st.refuel_price_each IS NOT NULL
              AND st.refuel_price_each <= ?
              AND COALESCE(st.fuel, 0) >= ?
              AND COALESCE(s.stronghold, 0) = 0
              AND st.system IS NOT NULL AND st.system != ''
              AND p.poi IS NOT NULL AND p.poi != ''
            ORDER BY st.refuel_price_each ASC, st.fuel DESC
        """, (int(max_price), int(min_fuel))).fetchall()
        for sid, poi, base, _pr, _fl, svcs in rows:
            if str(base) in denied:
                continue
            if 'refuel' not in [x.strip() for x in str(svcs or '').lower().split(',')]:
                continue                                # the refuel service is down or was never read
            out.setdefault(str(sid), (str(poi), str(base)))
    except Exception:
        pass
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    return out


def gouge_fuel_bases(data, max_price=8, min_fuel=200):
    """Return set of foreign player base_ids charging > max_price cr/u OR running dry (< min_fuel)."""
    out = set()
    if not data:
        return out
    db = Path(data) / 'store' / 'read.db'
    if not db.is_file():
        return out
    con = None
    try:
        import sqlite3
        con = sqlite3.connect('file:%s?mode=ro&immutable=1' % db, uri=True, timeout=2.0)
        rows = con.execute("""
            SELECT base FROM station_telemetry
            WHERE COALESCE(is_own, 0) = 0
              AND (
                (refuel_price_each IS NOT NULL AND refuel_price_each > ?)
                OR (fuel IS NOT NULL AND fuel < ?)
                OR COALESCE(public_access, 1) = 0
              )
        """, (int(max_price), int(min_fuel))).fetchall()
        for (bid,) in rows:
            if bid:
                out.add(str(bid))
    except Exception:
        pass
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    return out


def preferred_fuel_bases(data, max_price=3, min_fuel=1500):
    """Return set of base_ids and system_ids for own 0-cr CLTV depots UNION verified 1-3 cr/u public depots."""
    pref = set()
    for sid, (_poi, base) in owned_fuel_depots(data).items():
        pref.add(str(sid))
        pref.add(str(base))
    for sid, (_poi, base) in cheap_public_fuel_depots(data, max_price=max_price, min_fuel=min_fuel).items():
        pref.add(str(sid))
        pref.add(str(base))
    return pref


FUEL_STATIONS_TTL_S = 60.0     # the stations that sell fuel are shared process-wide for this long (worldcache)


def fuel_stations(data):
    """{system: (poi, base)} of the stations that sell fuel, shared by every runner thread of a process.

    Built from all ~500 scouting files plus three store reads; hunt.py's fuel_first, hunt_net, bursar, tug and
    upgrades ask it once per run or per leg. Uncached, one call took 0.6-0.8 s alone and over 30 s inside the run
    host (2026-12-02: four hunters stood in it through ten stack samples): each file read gives the interpreter lock
    away. The key holds read.db's signature (our depots and the public prices come from the store) and the
    denied-stations file's (a station that refused us is dropped at once); the scouting reads may be a minute old,
    and an expired value is served while one thread rebuilds it. The caller gets its own dict."""
    wc = _worldcache() if data else None
    if wc is None:
        return _fuel_stations_uncached(data)
    key = ("fuelplan_fuel_stations", str(data), wc.db_sig(data), wc.file_sig(Path(data) / 'fleet' / 'denied_stations.json'))
    return dict(wc.cached(key, FUEL_STATIONS_TTL_S, lambda: _fuel_stations_uncached(data), stale_s=wc.STALE_S, family=key[:2]))


def _fuel_stations_uncached(data):
    out = {}
    try:
        files = sorted((Path(data) / 'scouting').glob('*.json'))
    except OSError:
        return out
    for f in files:
        try:
            pois = json.loads(f.read_text(encoding='utf-8')).get('pois')
        except (OSError, ValueError, AttributeError):
            continue
        for pid, read in (pois.items() if isinstance(pois, dict) else []):
            if not isinstance(read, dict):
                continue
            base = read.get('base') if isinstance(read.get('base'), dict) else {}
            poi = read.get('poi') if isinstance(read.get('poi'), dict) else {}
            services = read.get('services') or base.get('services') or []
            if isinstance(services, list) and 'refuel' in services and base.get('id'):
                if is_foreign_player_station(base):
                    continue
                out.setdefault(f.stem, (poi.get('id') or pid, base['id']))
    gouge = gouge_fuel_bases(data) | _load_denied_bases(data)
    if gouge:
        out = {s: pb for s, pb in out.items() if pb[1] not in gouge}
    for sid, pair in cheap_public_fuel_depots(data).items():
        out.setdefault(sid, pair)
    for sid, pair in owned_fuel_depots(data).items():
        out[sid] = pair
    return out


def ship_jump_cost(ship):
    """Estimate real fuel burned per jump from live ship max_fuel and fitted speed/afterburner modules.
    SpaceMolt scales jump & POI travel fuel with ship scale and speed (05-galaxy.md): e.g. a Threshold
    with afterburner_iii burned 7 fuel/jump (14 for 2 jumps) and 2x afterburner_ii burned 10 fuel/jump."""
    if not isinstance(ship, dict):
        return SAFE_PER_JUMP
    mf = ship.get('max_fuel')
    base = max(SAFE_PER_JUMP, round(float(mf) / 45.0, 1)) if isinstance(mf, (int, float)) and mf > 0 else SAFE_PER_JUMP
    extra = 0.0
    for m in ship.get('modules') or []:
        tid = str((m.get('type') or m.get('type_id') or m.get('id') or '') if isinstance(m, dict) else m).lower()
        if 'afterburner' in tid or 'overdrive' in tid:
            if tid.endswith('_iii') or '_iii_' in tid:
                extra += 5.5
            elif tid.endswith('_ii') or '_ii_' in tid:
                extra += 4.0
            elif tid.endswith('_i') or '_i_' in tid:
                extra += 2.5
            else:
                extra += 3.5
    return round(base + extra, 1)


def ship_dock_reserve(ship):
    """Minimum fuel needed for intra-system POI travel + docking (speed-scaled)."""
    return max(6.0, ship_jump_cost(ship))


def nearest_fuel(lanes, src, stations, skip=(), prefer_bases=None):
    """(jumps, system, poi, base) of the station with fuel nearest src, the fewest jumps first, then by name; a
    station whose base is in `skip` (one that answered with no fuel) is passed over. When `prefer_bases` is
    provided (owned zero-rent CLTV fuel depots), an owned depot within +1 jump of the nearest NPC station
    wins over paying NPC fuel markups (never adding a jump over a 0-jump local station). None when unreachable."""
    dist = jumps(lanes, src, 99)
    pref = set(prefer_bases) if prefer_bases else set()
    best = None
    best_key = None
    for system, (poi, base) in stations.items():
        if base in skip:
            continue
        if system in dist:
            d = dist[system]
            is_pref = bool(pref and (base in pref or system in pref))
            if is_pref and d >= 1:
                eff_d = max(0, d - 2) if d <= 4 else (d - 1)
            else:
                eff_d = d
            key = (eff_d, 0 if is_pref else 1, d, system)
            if best_key is None or key < best_key:
                best_key = key
                best = (d, system, poi, base)
    return best


def fuel_short(tank, way, ship=None):
    if tank is None or way is None:
        return False
    if ship is None:
        return tank < PER_JUMP * way + SPARE
    per_jump = ship_jump_cost(ship)
    spare = max(SAFE_SPARE, ship_dock_reserve(ship) * 2.0)
    return tank < per_jump * way + spare


def shortest_path(lanes, src, dst, avoid=()):
    """Shortest system path [src, ..., dst] avoiding `avoid` systems (except src/dst), or None."""
    if not src or not dst:
        return None
    if src == dst:
        return [src]
    skip = set(avoid or ()) - {src, dst}
    parent = {src: None}
    q = deque([src])
    while q:
        u = q.popleft()
        for v in lanes.get(u) or []:
            if v in parent or v in skip:
                continue
            parent[v] = u
            if v == dst:
                path = [dst]
                cur = u
                while cur is not None:
                    path.append(cur)
                    cur = parent[cur]
                path.reverse()
                return path
            q.append(v)
    return None


def plan_refuel_hop(lanes, src, dst, stations, fuel, max_fuel=95, ship=None, skip=(), avoid=(), prefer_bases=None):
    """Choose an intermediate public refuel station (jumps, sys, poi, base) when `fuel` cannot safely
    reach `dst` in one direct leg. Returns None if direct flight is safe OR if no station is reachable."""
    if not src or not dst or src == dst or fuel is None:
        return None
    path = shortest_path(lanes, src, dst, avoid=avoid)
    if not path:
        return None
    total = len(path) - 1
    per_jump = ship_jump_cost(ship) if ship is not None else SAFE_PER_JUMP
    reserve = ship_dock_reserve(ship) if ship is not None else 8.0
    if float(fuel) >= per_jump * total + reserve:
        return None
    safe_lanes = {s: [n for n in nbrs if n not in set(avoid or ())] for s, nbrs in lanes.items() if s not in set(avoid or ())}
    if src not in safe_lanes:
        safe_lanes[src] = [n for n in (lanes.get(src) or []) if n not in set(avoid or ())]
    dist_src = jumps(safe_lanes, src, 99)
    dist_dst = jumps(safe_lanes, dst, 99)
    max_reach = int(max(0.0, (float(fuel) - reserve) // max(1.0, per_jump)))
    skip_set = set(skip or ())
    # 1. Furthest reachable station making strict progress toward dst
    best = None
    for s, (poi, base) in (stations or {}).items():
        if base in skip_set or s not in dist_src or s not in dist_dst:
            continue
        d_s, d_d = dist_src[s], dist_dst[s]
        if d_s <= max_reach and d_d < total:
            _is_p = bool(prefer_bases and (base in prefer_bases or s in prefer_bases))
            _eff_dd = max(0, d_d - 1) if _is_p else d_d
            cand = (_eff_dd, 0 if _is_p else 1, d_d, d_s, s, poi, base)
            if best is None or cand[:5] < best[:5]:
                best = cand
    if best is not None:
        return (best[3], best[4], best[5], best[6])
    # 2. Otherwise top up at nearest reachable fuel station if tank is not already near full
    mf = float(max_fuel or 95)
    if float(fuel) < 0.85 * mf:
        near = None
        for s, (poi, base) in (stations or {}).items():
            if base in skip_set or s not in dist_src:
                continue
            d_s = dist_src[s]
            if d_s <= max_reach:
                cand = (d_s, s, poi, base)
                if near is None or cand[:2] < near[:2]:
                    near = cand
        if near is not None:
            return near
    else:
        # Tank is already full: if a progress station is strictly closer than dst (e.g. 14 hops vs 17),
        # prefer trying that shorter bridge station over an even longer direct jump.
        bridge = None
        for s, (poi, base) in (stations or {}).items():
            if base in skip_set or s not in dist_src or s not in dist_dst:
                continue
            d_s, d_d = dist_src[s], dist_dst[s]
            if 0 < d_s < total and d_d < total:
                cand = (d_s, d_d, s, poi, base)
                if bridge is None or cand[:3] < bridge[:3]:
                    bridge = cand
        if bridge is not None:
            return (bridge[0], bridge[2], bridge[3], bridge[4])
    return None


def route_max_gap(lanes, src, dst, stations, avoid=()):
    """Minimax largest single-tank hop (in jumps) between consecutive public fuel stations from src to dst.
    Returns int jumps, or None if disconnected."""
    if not src or not dst:
        return None
    if src == dst:
        return 0
    import heapq
    avoid_set = set(avoid or ()) - {src, dst}
    safe_lanes = {s: [n for n in nbrs if n not in avoid_set] for s, nbrs in lanes.items() if s not in avoid_set}
    nodes = sorted(set((stations or {}).keys()) - avoid_set | {src, dst})
    dists = {u: jumps(safe_lanes, u, 99) for u in nodes}
    if dst not in dists.get(src, {}):
        return None
    best = {src: 0}
    pq = [(0, src)]
    while pq:
        gap, u = heapq.heappop(pq)
        if gap > best.get(u, 9999):
            continue
        if u == dst:
            return gap
        du = dists[u]
        for v in nodes:
            if v == u or v not in du:
                continue
            ng = max(gap, du[v])
            if ng < best.get(v, 9999):
                best[v] = ng
                heapq.heappush(pq, (ng, v))
    return None


def can_reach_with_refuels(lanes, src, dst, stations, ship=None, avoid=()):
    """True when `ship`'s full fuel tank can cross the largest station-to-station gap from src to dst."""
    gap = route_max_gap(lanes, src, dst, stations, avoid=avoid)
    if gap is None:
        return False
    if gap == 0:
        return True
    mf = float((ship or {}).get('max_fuel') or 95.0)
    per_jump = ship_jump_cost(ship) if ship is not None else SAFE_PER_JUMP
    reserve = ship_dock_reserve(ship) if ship is not None else 8.0
    return mf >= per_jump * gap + reserve


def way(lanes, here, there, then=None):
    """Jumps from here to there, and on to then when given; None when the chart has no way for a leg."""
    if not here or not there:
        return None
    first = jumps(lanes, here, 99).get(there)
    if first is None:
        return None
    if not then:
        return first
    second = jumps(lanes, there, 99).get(then)
    return None if second is None else first + second


def refuelled_short(fuel, max_fuel):
    """True when a tank read after a station's refuel stands under LOW_SHARE of its size: the station sold no fuel
    (The Levy answered station_fuel_empty on 2026-11-22). An unread tank is not judged."""
    if not isinstance(fuel, (int, float)) or not isinstance(max_fuel, (int, float)) or max_fuel <= 0:
        return False
    return fuel < LOW_SHARE * max_fuel



# Verified default tolls for active public player jumpgates (updated dynamically in gate_tolls.json).
DEFAULT_GATE_TOLLS = {
    ("kochab", "miaplacidus"): 200,
    ("mile_mark", "tiaki"): 100,
}
DEFAULT_MAX_GATE_TOLL = 500
DEFAULT_CR_PER_JUMP = 120.0


def _gate_key(a, b):
    sa, sb = str(a or "").strip(), str(b or "").strip()
    return "%s|%s" % (sa, sb) if sa <= sb else "%s|%s" % (sb, sa)



GATE_CACHE_TTL_S = 30.0       # the gate and wormhole tables are shared process-wide for this long (worldcache)


def _worldcache():
    """The process-wide cache module, or None where game/fleet is not on the path (the readers then run uncached)."""
    try:
        import worldcache
        return worldcache
    except Exception:
        return None


def load_wormholes(data):
    """The charted wormhole pairs, read once per store copy and shared by every runner thread (worldcache, 30 s).

    A planner pass asks for this table once per candidate lane (259 times in one hub_upkeep pick, measured
    2026-12-02); uncached, each call scanned `places` in read.db and 87 haulers starting together stalled each
    other for ten minutes on the runner's one Python core. The key holds read.db's signature, so a new store copy
    is read at once. The caller gets its own dict."""
    if not data:
        return {}
    wc = _worldcache()
    if wc is None:
        return _load_wormholes_uncached(data)
    return dict(wc.cached(("fuelplan_wormholes", str(data), wc.db_sig(data)), GATE_CACHE_TTL_S,
                          lambda: _load_wormholes_uncached(data)))


def _load_wormholes_uncached(data):
    """Return {(sys_a, sys_b): 0, (sys_b, sys_a): 0} for active non-collapsed charted wormhole pairs.

    Reads live `places` from `data/store/read.db` (strictly read-only): pairs `wh_entrance_<pair>`
    with `wh_exit_<pair>` (excluding `wormhole_collapsed`) so toll-aware routing automatically uses
    discovered 0-toll wormhole hyper-lanes the instant Intel scouts chart them with survey_system.
    """
    out = {}
    if not data:
        return out
    db_path = Path(data) / "store" / "read.db"
    if not db_path.is_file():
        return out
    import sqlite3
    conn = None
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True, timeout=1.5)
        rows = conn.execute(
            "SELECT system, poi, kind FROM places WHERE LOWER(COALESCE(kind, '')) LIKE '%wormhole%' "
            "AND LOWER(COALESCE(kind, '')) NOT LIKE '%collapsed%'"
        ).fetchall()
        pairs = {}
        for sys_id, poi_id, _kind in rows:
            sid = str(sys_id or "").strip()
            pid = str(poi_id or "").strip()
            if not sid or not pid:
                continue
            m = re.match(r"^wh_(?:entrance|exit)_([A-Za-z0-9_-]+)$", pid)
            if not m:
                continue
            key = m.group(1)
            pairs.setdefault(key, set()).add(sid)
        for syss in pairs.values():
            slist = sorted(syss)
            if len(slist) == 2 and slist[0] != slist[1]:
                out[(slist[0], slist[1])] = 0
                out[(slist[1], slist[0])] = 0
    except Exception:
        return {}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return out


def load_gates(data, max_toll=DEFAULT_MAX_GATE_TOLL, now=None):
    """The usable jumpgate and wormhole edges, shared by every runner thread (worldcache, 30 s).

    The key holds the signatures of gate_tolls.json, map.json and read.db, so a recorded gate block
    (record_gate_block rewrites gate_tolls.json) or a new map is read at once; only the lapse of a block's
    `blocked_until` may be seen up to 30 s late. A caller that passes `now` (tests, replays) reads uncached.
    The caller gets its own dict."""
    if not data:
        return {}
    wc = _worldcache()
    if wc is None or now is not None:
        return _load_gates_uncached(data, max_toll, now)
    cap = int(max_toll) if max_toll is not None else DEFAULT_MAX_GATE_TOLL
    dpath = Path(data)
    key = ("fuelplan_gates", str(data), cap, wc.file_sig(dpath / "fleet" / "gate_tolls.json"),
           wc.file_sig(dpath / "station" / "map.json"), wc.db_sig(data))
    return dict(wc.cached(key, GATE_CACHE_TTL_S, lambda: _load_gates_uncached(data, max_toll, None)))


def _load_gates_uncached(data, max_toll=DEFAULT_MAX_GATE_TOLL, now=None):
    """Return {(u, v): toll_cr, (v, u): toll_cr} for online, non-blocked jumpgates with toll <= max_toll.

    Reads live online jumpgates from data/station/map.json and verified tolls / circuit-breaker
    blocks from data/fleet/gate_tolls.json. Unknown gates without a verified toll are excluded
    until observed, preventing toll-hike traps.
    """
    out = {}
    if not data:
        return out
    dpath = Path(data)
    now_t = time.time() if now is None else float(now)
    cap = int(max_toll) if max_toll is not None else DEFAULT_MAX_GATE_TOLL
    if cap < 0:
        return out

    tolls_cache = {}
    tp = dpath / "fleet" / "gate_tolls.json"
    if tp.is_file():
        try:
            raw = json.loads(tp.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                tolls_cache = raw
        except (OSError, ValueError):
            pass

    online_pairs = []
    mp = dpath / "station" / "map.json"
    if mp.is_file():
        try:
            mj = json.loads(mp.read_text(encoding="utf-8"))
            for g in (mj.get("gates") or []):
                if not isinstance(g, dict) or not g.get("online", True):
                    continue
                fa = str(g.get("from") or g.get("from_system") or "").strip()
                tb = str(g.get("to") or g.get("to_system") or "").strip()
                if fa and tb and fa != tb:
                    online_pairs.append((fa, tb))
        except (OSError, ValueError):
            pass
    if not online_pairs and tolls_cache:
        for k, rec in tolls_cache.items():
            if "|" in str(k) and isinstance(rec, dict) and rec.get("ok", True):
                fa, tb = str(k).split("|", 1)
                if fa and tb:
                    online_pairs.append((fa, tb))

    for fa, tb in online_pairs:
        gk = _gate_key(fa, tb)
        rec = tolls_cache.get(gk) if isinstance(tolls_cache.get(gk), dict) else None
        if rec is not None:
            if float(rec.get("blocked_until") or 0) > now_t:
                continue
            if not rec.get("ok", True):
                continue
            if rec.get("toll") is None:
                continue
            toll = int(rec.get("toll") or 0)
        else:
            pair = (fa, tb) if fa <= tb else (tb, fa)
            if pair not in DEFAULT_GATE_TOLLS:
                continue
            toll = int(DEFAULT_GATE_TOLLS[pair])
        if 0 <= toll <= cap:
            out[(fa, tb)] = toll
            out[(tb, fa)] = toll
    # Merge live 0-toll active charted wormhole hyper-lanes (discovered by Intel survey_system)
    for edge, wtoll in load_wormholes(data).items():
        if edge not in out or wtoll < out[edge]:
            out[edge] = wtoll
    return out


def record_gate_block(data, a, b, reason="gate_refused", ttl_s=1800, now=None):
    """Circuit-breaker: blacklist a jumpgate edge for `ttl_s` seconds after gate_refused/gate_toll."""
    if not data or not a or not b:
        return
    tp = Path(data) / "fleet" / "gate_tolls.json"
    now_t = int(time.time() if now is None else now)
    cache = {}
    if tp.is_file():
        try:
            raw = json.loads(tp.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cache = raw
        except (OSError, ValueError):
            pass
    gk = _gate_key(a, b)
    rec = dict(cache.get(gk) or {})
    rec["ok"] = False
    rec["blocked_until"] = now_t + max(60, int(ttl_s))
    rec["reason"] = str(reason or "blocked")[:80]
    rec["updated_at"] = now_t
    cache[gk] = rec
    try:
        tp.parent.mkdir(parents=True, exist_ok=True)
        tmp = tp.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cache, indent=1, sort_keys=True) + "\n", encoding="ascii")
        tmp.replace(tp)
    except OSError:
        pass


def update_gate_toll(data, a, b, toll_cr, ok=True, now=None):
    """Persist a live-verified jumpgate toll observed from spacemolt/find_route."""
    if not data or not a or not b:
        return
    tp = Path(data) / "fleet" / "gate_tolls.json"
    now_t = int(time.time() if now is None else now)
    cache = {}
    if tp.is_file():
        try:
            raw = json.loads(tp.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cache = raw
        except (OSError, ValueError):
            pass
    gk = _gate_key(a, b)
    cache[gk] = {
        "toll": max(0, int(toll_cr)),
        "ok": bool(ok),
        "blocked_until": 0 if ok else (now_t + 1800),
        "updated_at": now_t,
    }
    try:
        tp.parent.mkdir(parents=True, exist_ok=True)
        tmp = tp.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cache, indent=1, sort_keys=True) + "\n", encoding="ascii")
        tmp.replace(tp)
    except OSError:
        pass


def weighted_dists(lanes, src, gates=None, avoid=(), max_hops=24, cr_per_jump=DEFAULT_CR_PER_JUMP, max_toll=DEFAULT_MAX_GATE_TOLL, pilot_credits=None):
    """Toll-aware Dijkstra distances from `src`.

    Returns {system_id: (hops, toll_cr, total_cost_cr)} where each normal lane costs `cr_per_jump`
    and each jumpgate edge costs `cr_per_jump + toll_cr`. A jumpgate is taken ONLY when its
    fuel + time savings strictly exceed the toll AND the pilot can afford toll + 500 cr reserve.
    """
    if not src:
        return {}
    skip = set(avoid or ()) - {src}
    cpj = max(1.0, float(cr_per_jump or DEFAULT_CR_PER_JUMP))
    cap = int(max_toll) if max_toll is not None else DEFAULT_MAX_GATE_TOLL
    g_adj = {}
    for (u, v), toll in (gates or {}).items():
        if toll is not None and 0 <= int(toll) <= cap:
            g_adj.setdefault(u, []).append((v, int(toll)))
    best = {src: (0.0, 0, 0)}
    pq = [(0.0, 0, 0, src)]
    while pq:
        cost, hops, toll_sum, u = heapq.heappop(pq)
        cur_b = best.get(u)
        if cur_b is not None and (cost, hops, toll_sum) > cur_b:
            continue
        if hops >= max_hops:
            continue
        for v in (lanes.get(u) or ()):
            if v in skip:
                continue
            nc, nh, nt = cost + cpj, hops + 1, toll_sum
            prev = best.get(v)
            if prev is None or (nc, nh, nt) < prev:
                best[v] = (nc, nh, nt)
                heapq.heappush(pq, (nc, nh, nt, v))
        for v, gtoll in (g_adj.get(u) or ()):
            if v in skip:
                continue
            nt = toll_sum + gtoll
            if pilot_credits is not None and float(pilot_credits) < float(nt + 500):
                continue
            nc, nh = cost + cpj + float(gtoll), hops + 1
            prev = best.get(v)
            if prev is None or (nc, nh, nt) < prev:
                best[v] = (nc, nh, nt)
                heapq.heappush(pq, (nc, nh, nt, v))
    return {s: (h, t, round(c, 1)) for s, (c, h, t) in best.items()}


def weighted_shortest_path(lanes, src, dst, gates=None, avoid=(), max_hops=30, cr_per_jump=DEFAULT_CR_PER_JUMP, max_toll=DEFAULT_MAX_GATE_TOLL, pilot_credits=None):
    """Toll-aware shortest path [src, ..., dst] returning (path, hops, toll_cr) or (None, None, 0)."""
    if not src or not dst:
        return None, None, 0
    if src == dst:
        return [src], 0, 0
    skip = set(avoid or ()) - {src, dst}
    cpj = max(1.0, float(cr_per_jump or DEFAULT_CR_PER_JUMP))
    cap = int(max_toll) if max_toll is not None else DEFAULT_MAX_GATE_TOLL
    g_adj = {}
    for (u, v), toll in (gates or {}).items():
        if toll is not None and 0 <= int(toll) <= cap:
            g_adj.setdefault(u, []).append((v, int(toll)))
    best = {src: (0.0, 0, 0)}
    parent = {src: None}
    pq = [(0.0, 0, 0, src)]
    while pq:
        cost, hops, toll_sum, u = heapq.heappop(pq)
        if u == dst:
            path = []
            cur = dst
            while cur is not None:
                path.append(cur)
                cur = parent.get(cur)
            path.reverse()
            return path, hops, toll_sum
        cur_b = best.get(u)
        if cur_b is not None and (cost, hops, toll_sum) > cur_b:
            continue
        if hops >= max_hops:
            continue
        for v in (lanes.get(u) or ()):
            if v in skip:
                continue
            nc, nh, nt = cost + cpj, hops + 1, toll_sum
            prev = best.get(v)
            if prev is None or (nc, nh, nt) < prev:
                best[v] = (nc, nh, nt)
                parent[v] = u
                heapq.heappush(pq, (nc, nh, nt, v))
        for v, gtoll in (g_adj.get(u) or ()):
            if v in skip:
                continue
            nt = toll_sum + gtoll
            if pilot_credits is not None and float(pilot_credits) < float(nt + 500):
                continue
            nc, nh = cost + cpj + float(gtoll), hops + 1
            prev = best.get(v)
            if prev is None or (nc, nh, nt) < prev:
                best[v] = (nc, nh, nt)
                parent[v] = u
                heapq.heappush(pq, (nc, nh, nt, v))
    return None, None, 0

def main():
    args = sys.argv[1:]
    if not args or args[0] in ('-h', '--help') or len([a for a in args if not a.startswith('--')]) < 2:
        sys.exit(__doc__)
    tank = float(args[args.index('--tank') + 1]) if '--tank' in args else None
    plain = [a for i, a in enumerate(args) if not a.startswith('--') and (i == 0 or args[i - 1] != '--tank')]
    repo = Path(__file__).resolve().parent.parent
    lanes, _home = chart(repo)
    n = way(lanes, plain[0], plain[1], plain[2] if len(plain) > 2 else None)
    need = None if n is None else PER_JUMP * n + SPARE
    print('WAY %s: %s jumps, a tank of %s needed%s' % (' -> '.join(plain[:3]), n, need,
          '' if tank is None else '; tank %s: %s' % (tank, 'SHORT' if fuel_short(tank, n) else 'holds')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
