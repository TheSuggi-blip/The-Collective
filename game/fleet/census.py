"""Read one system whole with one pilot: every place's deposits and creatures, and
the station's order book and mission board. Reads only: nothing is attacked or bought.

Usage: python3 -I census.py <pilot> <system_id> [--stay] [--route ID]

Flies to the system, lists its places (`get_system`), visits every belt, ice
field, gas cloud and nebula (`get_poi`: what is left of each resource;
`get_nearby`: creatures by species, pirates, other pilots), then docks at each
station of the system and saves its order book and mission board. Ends docked
at the pilot's home base (its empire's capital, home_of; Central Nexus when no read
places it), or with --stay at the system's last station (docked nowhere: at the
nearest station with fuel, end_stop).

Writes, in the unit's data folder (never the repository):
  scouting/<system>.json   the system and each place's deposits
  wildlife/<system>.json   creatures per place
  market/<base>.json       order book        missions/<base>.json   mission board
While it runs the pilot carries an order file (census <system>); one row goes
to data/routes/runs.jsonl. Prints one line per place and a RESULT line.

Pirates: each place's entry in wildlife/<system>.json keeps, beside the count
(`pirates`), every pirate `get_nearby` lists (`pirate_list`: name, faction, tier,
hull, shield, status), and the history row names them per place, so that
Military reads what stood where (requests.log ENT-182). A census reads and leaves.

Chain: a census route whose file sets `"chain": N` (and `chain_jumps`, default 2)
reads, after the first system, up to N more systems of its own list before it
turns home: the nearest within `chain_jumps` lanes (game/map/galaxy.tsv) that is
due by the route's `every_minutes`, never read first, not read by another ship
now (the order files) and not on this run; only while the tank holds the way
there and home with room to spare. The order file names the system being read
and each system gets its own row. Without `chain` nothing changes.

Fuel: before it flies, the census weighs the tank against the way to the system and on to
the nearest station that sells fuel (a station whose own read in data/scouting lists the
service `refuel`; no pirate stronghold), by the chain's rule (1.5 a jump and 15 over); short,
it takes fuel at the station nearest the ship first, and when even then the tank is short it
writes a row `not flown` and ends. After the read, a ship in a system without a station whose
tank is short of home takes fuel at the nearest station first (with --stay it ends docked
there). A ship never ends a census in space on a tank that cannot leave (2026-11-22). With
--stay a ship docked nowhere (a foreign station refused it) ends at the nearest station with
fuel, never sent across the galaxy to Central Nexus (2026-11-23).

Survey: a pilot whose live file (data/fleet/ships/<pilot>.json) lists a survey
scanner among its modules runs `survey_system` once in each system it reads, on
arrival and before `get_system`, so that a place the survey reveals is read in the
same pass. The answer is kept in scouting/<system>.json (`survey`) and the history
row says `surveyed`. It is the one action that trains scanning (catalog skills;
5 XP for the first survey, observations kind survey). A ship without a scanner
reads as before.

Books from afar: at each station it docks at, the census also reads the books of up to eight other stations
whose market/<base>.json is over an hour old, the stalest first (`view_market` with `base_id`, game 0.728.0:
the live book of any charted station, read while docked), and saves each with the source
`view_market base_id, own ship docked at <base>`. A read costs no tick; the first answer without a book ends it."""
import atexit
import fcntl
import http.client
import json
import os
import pathlib
import re
import select
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

GATE = 'http://172.30.0.32:7580'
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

LISTEN_SLICE = 5.0           # seconds a goal waits for the engine's answer before the run asks again whether it was told to stop


def listen(sock, seconds):
    """True when `sock` has something to read within `seconds`: the engine's answer, or the end of the connection."""
    try:
        poller = select.poll()
    except AttributeError:                     # no poll() on this system: select() (descriptors under 1024 only)
        return bool(select.select([sock], [], [], max(0.0, seconds))[0])
    poller.register(sock, select.POLLIN | select.POLLPRI | select.POLLERR | select.POLLHUP)
    return bool(poller.poll(max(0.0, seconds) * 1000.0))


class ListeningConnection(http.client.HTTPConnection):
    """The connection a goal is sent on. The engine answers a goal when the goal has ended, minutes later, and a run
    that waited in one read heard no stop for all that time (runhost.py tells a run to stop at its next sleep;
    2026-12-02 about 60 runs a handover were still on the retiring worker when it was killed). This one calls the
    run's own sleep, time.sleep(0), before it sends and every LISTEN_SLICE seconds while it waits: a run told to
    stop leaves there (SystemExit) before it starts a new goal or within LISTEN_SLICE seconds of the stop, and urllib
    closes the connection as the end of the worker would. The engine's goal goes on and the dispatcher gives the
    ship work when the engine shows it idle. As a process the sleep is the real one and a signal ends the wait as
    before. A wait past the timeout ends as a read past it did: TimeoutError."""

    def connect(self):
        time.sleep(0)                          # told to stop: no new goal is sent
        super().connect()

    def getresponse(self):
        limit = self.timeout if isinstance(self.timeout, (int, float)) and self.timeout > 0 else None
        end = None if limit is None else time.monotonic() + limit
        while self.sock is not None and not listen(self.sock, LISTEN_SLICE if end is None else min(LISTEN_SLICE, max(0.0, end - time.monotonic()))):
            time.sleep(0)                      # the run's own sleep: told to stop, it raises here
            if end is not None and time.monotonic() >= end:
                raise TimeoutError('timed out')
        return super().getresponse()


class ListeningHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(ListeningConnection, req)


LISTENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), ListeningHandler())     # the goals' opener

DATA = pathlib.Path('/srv/collective/data')
REPO = pathlib.Path(__file__).resolve().parent.parent       # game/: the route files and the chart
HOME = {'systemId': 'nexus_prime', 'poiId': 'the_core', 'baseId': 'central_nexus', 'refuel': True}
FIELDS = ('asteroid_belt', 'ice_field', 'gas_cloud', 'nebula', 'anomaly', 'debris_field', 'comet')
pilot, system_id = sys.argv[1], sys.argv[2]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import division                                   # noqa: E402  the division's lock: own ships only, never a pilot another program flies
division.require(pilot)
P = urllib.parse.quote(pilot, safe='')


def now():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


NO_ORDER = '--no-order' in sys.argv
ORDER = DATA / 'fleet' / 'orders' / f'{pilot}.json'
if not NO_ORDER:
    ORDER.parent.mkdir(parents=True, exist_ok=True)
    ORDER.write_text(json.dumps({'pilot': pilot, 'what': 'census ' + system_id, 'since': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}), encoding='utf-8')
    atexit.register(lambda: ORDER.exists() and ORDER.unlink())
STARTED = time.time()


def say(text):
    print(time.strftime('%H:%M:%S', time.gmtime()), pilot, text, flush=True)
    try:
        os.utime(ORDER)                           # still at it
    except OSError:
        pass


def ship_file_name(pilot_name):
    return (re.sub(r'[^A-Za-z0-9_.-]', '_', str(pilot_name or ''))[:60] or 'pilot') + '.json'


def load_ship_doc(data_dir, pilot_name):
    sdir = Path(data_dir) / 'fleet' / 'ships'
    for fname in (ship_file_name(pilot_name), f'{pilot_name}.json'):
        fp = sdir / fname
        if fp.is_file():
            try:
                doc = json.loads(fp.read_text(encoding='utf-8'))
                if isinstance(doc, dict):
                    return doc
            except (OSError, ValueError):
                pass
    return None


def is_station_denied(data_dir, base_id, now_t=None, ttl_s=43200.0):
    if not base_id:
        return False
    now_t = time.time() if now_t is None else float(now_t)
    dp = Path(data_dir) / 'fleet' / 'denied_stations.json'
    if not dp.is_file():
        return False
    try:
        doc = json.loads(dp.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    if not isinstance(doc, dict):
        return False
    rec = doc.get(str(base_id))
    if isinstance(rec, (int, float)):
        return (now_t - float(rec)) < ttl_s
    if isinstance(rec, dict):
        return (now_t - float(rec.get('at') or 0.0)) < ttl_s
    return False


def mark_station_denied(data_dir, base_id, reason='access_denied', now_t=None, ttl_s=43200.0):
    if not base_id:
        return
    now_t = time.time() if now_t is None else float(now_t)
    fdir = Path(data_dir) / 'fleet'
    fdir.mkdir(parents=True, exist_ok=True)
    dp = fdir / 'denied_stations.json'
    lp = fdir / 'denied_stations.lock'
    with open(lp, 'w', encoding='ascii') as lfh:
        fcntl.flock(lfh, fcntl.LOCK_EX)
        try:
            try:
                doc = json.loads(dp.read_text(encoding='utf-8')) if dp.is_file() else {}
            except (OSError, ValueError):
                doc = {}
            if not isinstance(doc, dict):
                doc = {}
            cleaned = {}
            for k, v in doc.items():
                at_t = float(v.get('at') or 0.0) if isinstance(v, dict) else (float(v) if isinstance(v, (int, float)) else 0.0)
                if (now_t - at_t) < ttl_s:
                    cleaned[str(k)] = v
            cleaned[str(base_id)] = {'at': int(now_t), 'reason': str(reason)[:80]}
            write_json(dp, cleaned)
        finally:
            fcntl.flock(lfh, fcntl.LOCK_UN)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    tmp.write_text(json.dumps(value, separators=(',', ':')), encoding='utf-8')
    os.replace(tmp, path)


def call(path, body, timeout=900):
    req = urllib.request.Request(GATE + path, data=json.dumps(body).encode(), method='POST', headers={'Content-Type': 'application/json'})
    try:
        with (LISTENER if path.endswith('/goal') else OPENER).open(req, timeout=timeout) as r:     # a goal listens for the stop
            return r.status, json.loads(r.read().decode('utf-8', 'replace') or '{}')
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode('utf-8', 'replace') or '{}')
        except ValueError:
            return e.code, {}
    except Exception as e:
        return 0, {'error': f'{type(e).__name__}: {e}'}


def wallet():
    """The pilot's credits from the engine's answer for the account, or None when it holds none."""
    try:
        with OPENER.open(urllib.request.Request(GATE + f'/accounts/{P}'), timeout=60) as r:
            value = ((json.loads(r.read().decode('utf-8', 'replace') or '{}').get('state') or {}).get('credits'))
    except Exception:
        return None
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


WALLET_BEFORE = wallet()


def free_from_battle():
    """A goal refused `in_battle`: set the battle stance flee and wait, three minutes at most, until the ship is out.
    The engine's combat mode flee leaves the battle stance as it was (requests ENT-090; the same step as route_run.py)."""
    raw('stance', {'stance': 'flee'}, 'spacemolt_battle')
    for _ in range(18):
        time.sleep(10)
        if not raw('status', group='spacemolt_battle').get('is_participant'):
            say('out of the battle after the stance flee')
            return True
    say('still in a battle three minutes after the stance flee')
    return False


LAST_GOAL_ERR = ''


def goal(kind, options):
    global LAST_GOAL_ERR
    LAST_GOAL_ERR = ''
    d = {}
    for _attempt in range(4):
        status, d = call(f'/accounts/{P}/goal', {'type': kind, 'options': options})
        if status == 200 and d.get('success'):
            return True
        _err = str(d.get('message') or d.get('error') or '').lower()
        LAST_GOAL_ERR = _err
        if 'in_battle' in _err.replace(' ', '_'):
            free_from_battle()                                               # then the next try
            continue
        if any(k in _err for k in ('access denied', 'insufficient fuel', 'forbidden', 'unauthorized', 'cannot dock', 'not docked')):
            break                                                            # permanent failure: do not waste 2+ min retrying
        if 'already pending' in _err or 'already being processed' in _err:
            time.sleep(11.0)
            continue
        time.sleep(12.0)
    say(f'goal {kind} failed: {str(d.get("message") or d.get("error"))[:120]}')
    return False


def raw(action, params=None, group='spacemolt'):
    _, d = call(f'/accounts/{P}/raw', {'toolGroup': group, 'action': action, 'params': params or {}}, timeout=120)
    sc = d.get('structuredContent')
    return sc if isinstance(sc, dict) else {}


def save_station(base, system):
    items = raw('view_market', group='spacemolt_market').get('items') or []
    if items:
        rows = [{k: i.get(k) for k in ('item_id', 'item_name', 'category', 'best_buy', 'best_buy_qty', 'buy_quantity', 'best_sell', 'best_sell_qty', 'sell_quantity')} for i in items if isinstance(i, dict)]
        write_json(DATA / 'market' / f'{base}.json', {'base': base, 'system': system, 'read_at': now(), 'source': 'view_market, own ship docked', 'items': rows})
    ms = raw('get_missions').get('missions') or []
    keep = [{k: m.get(k) for k in ('template_id', 'mission_id', 'title', 'type', 'difficulty', 'rewards', 'objectives', 'expires_in_ticks', 'giver')} for m in ms if isinstance(m, dict)]
    if keep:
        write_json(DATA / 'missions' / f'{base}.json', {'base': base, 'system': system, 'read_at': now(), 'source': 'get_missions, own ship docked', 'missions': keep})
    return len(items), len(keep)


REMOTE_BOOKS = 8            # other stations' books a docked census reads from afar at each dock (game 0.728.0)
REMOTE_AGE = 3600           # seconds: a book younger than this is left as it is


def stale_books(data, here, now, limit, age):
    """[(base, system)] of the station books in data/market that a census docked at `here` reads from afar
    (view_market with base_id, game 0.728.0): every file that is one station's book (it holds `items`; the
    ledger's history files, ladders.json and temporary files are not), not `here`, older than `age` seconds by
    its time on disk, the stalest first, at most `limit`."""
    folder = Path(data) / 'market'
    out = []
    try:
        files = list(folder.iterdir())
    except OSError:
        return []
    for f in files:
        if f.suffix != '.json' or f.name.startswith('history') or f.stem == here:
            continue
        try:
            seen = now - f.stat().st_mtime
            if seen < age:
                continue
            book = json.loads(f.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(book, dict) and 'items' in book:
            out.append((-seen, f.stem, str(book.get('system') or '')))
    out.sort()
    return [(base, system) for _, base, system in out[:limit]]


def save_remote_books(here):
    """Read and save the books of up to REMOTE_BOOKS other stations from the station docked at (stale_books);
    stops at the first answer without a book (a station not charted, or the ship not docked). The number saved."""
    saved = 0
    for base, system in stale_books(DATA, here, time.time(), REMOTE_BOOKS, REMOTE_AGE):
        items = raw('view_market', {'base_id': base}, 'spacemolt_market').get('items')
        if not isinstance(items, list):
            break
        rows = [{k: i.get(k) for k in ('item_id', 'item_name', 'category', 'best_buy', 'best_buy_qty', 'buy_quantity', 'best_sell', 'best_sell_qty', 'sell_quantity')} for i in items if isinstance(i, dict)]
        write_json(DATA / 'market' / f'{base}.json', {'base': base, 'system': system, 'read_at': now(), 'source': f'view_market base_id, own ship docked at {here}', 'items': rows})
        saved += 1
    return saved


def pirate_details(near):
    """The pirates `get_nearby` lists at a place, each with what Military reads (name, faction, tier, hull, shield,
    status); an answer without a list keeps nothing."""
    keys = ('name', 'faction', 'tier', 'hull', 'max_hull', 'shield', 'max_shield', 'status', 'is_boss')
    found = near.get('pirates') if isinstance(near, dict) else None
    if not isinstance(found, list):
        return []
    return [{k: p.get(k) for k in keys if k in p} for p in found if isinstance(p, dict)]


def scanner_fitted(ship):
    """True when the ship's live file lists a survey scanner among its modules (by type or by name)."""
    mods = ship.get('modules') if isinstance(ship, dict) else None
    if not isinstance(mods, list):
        return False
    return any(
        isinstance(m, dict) and any(k in str(m.get('type') or m.get('id') or m.get('name') or '').lower().replace(' ', '_')
                                    for k in ('survey_scanner', 'anomaly_detector'))
        for m in mods
    )


def cloak_fitted(ship):
    """True when the ship's live file lists a cloaking device among its modules."""
    mods = ship.get('modules') if isinstance(ship, dict) else None
    if not isinstance(mods, list):
        return False
    return any(isinstance(m, dict) and 'cloak' in str(m.get('type') or m.get('name') or '').lower().replace(' ', '_')
               for m in mods)


def recent_pirate_raid_systems(data, hours=2.0, now_t=None):
    """Systems with active pirate battles in read.db:public_battles over the last `hours`."""
    out = set()
    db = Path(data) / 'store' / 'read.db'
    if not db.is_file():
        return out
    con = None
    try:
        import sqlite3
        con = sqlite3.connect('file:%s?mode=ro&immutable=1' % db, uri=True, timeout=2.0)
        tbls = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'public_battles' in tbls:
            cut = (time.time() if now_t is None else float(now_t)) - float(hours) * 3600.0
            for (s_id,) in con.execute("SELECT DISTINCT system FROM public_battles WHERE category='pirate' AND t >= ?", (cut,)):
                if s_id:
                    out.add(str(s_id))
    except Exception:
        pass
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    return out


def jumps(lanes, src, reach):
    """{system: lanes from src} for every system within `reach` lanes, by the chart's lanes."""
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


def next_system(route, here, lanes, data, busy, done, now, reach):
    """The system a chained census reads next: of the route's own list, within `reach` lanes of `here`, due by its
    `every_minutes` (the age of data/scouting/<system>.json, the dispatcher's rule), not being read by another ship
    (`busy`) and not read on this run (`done`); the nearest first, a never-read one before a stale one, then the
    stalest. None when no system is due within reach."""
    near = jumps(lanes, here, reach)
    raided = recent_pirate_raid_systems(data, hours=2.0, now_t=now) if 'recent_pirate_raid_systems' in globals() else set()
    cands = list(route.get('systems') or [])
    if route.get('all_systems'):
        # Dynamic 100% galaxy sweep: include every reachable non-stronghold system (never-scouted prioritized first!)
        sh_set = strongholds() if 'strongholds' in globals() else set()
        seen_c = set(cands)
        for s_id in near:
            if s_id not in seen_c and s_id not in sh_set:
                cands.append(s_id)
                seen_c.add(s_id)
    best = None
    for system in cands:
        if system in busy or system in done or system not in near or system in raided:
            continue
        try:
            age = now - (Path(data) / 'scouting' / (system + '.json')).stat().st_mtime
        except OSError:
            age = float('inf')
        if age < route.get('every_minutes', 60) * 60:
            continue
        key = (near[system], 0 if age == float('inf') else 1, -age)
        if best is None or key < best[0]:
            best = (key, system)
    return best[1] if best else None


def fuel_stations(data):
    """{system: (poi, base)} of the stations whose own census read (data/scouting/<system>.json) lists the
    service `refuel`: where a scout can take on fuel. A broken file or a place without a base counts as none."""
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
                bid = str(base.get('id') or '').strip()
                ftag = str(base.get('faction_tag') or '').strip().upper()
                is_foreign = (ftag != 'CLTV') and (
                    bool(base.get('faction_id') or base.get('owner') or base.get('owner_id'))
                    or (len(bid) == 32 and all(ch in '0123456789abcdef' for ch in bid.lower()))
                )
                if is_foreign:
                    continue
                out.setdefault(f.stem, (poi.get('id') or pid, base['id']))
    # Also include our own active [CLTV] Lockbox/Outpost hubs (excluding any under active pirate raid!)
    try:
        emp_p = Path(data) / 'empire' / 'empire.json'
        if emp_p.is_file():
            emp_d = json.loads(emp_p.read_text(encoding='utf-8'))
            raided_f = recent_pirate_raid_systems(data, hours=2.0)
            for fac in (emp_d.get('facilities') or []):
                if isinstance(fac, dict) and fac.get('type') in ('faction_lockbox', 'outpost') and fac.get('status') == 'active':
                    fsys, fpoi, fbase = str(fac.get('system') or ''), str(fac.get('poi') or ''), str(fac.get('base') or '')
                    if fsys and fpoi and fbase and fsys not in raided_f:
                        out.setdefault(fsys, (fpoi, fbase))
    except Exception:
        pass
    return out


def nearest_fuel(lanes, src, stations):
    """(jumps, system, poi, base) of the station with fuel (fuel_stations) nearest `src` by the chart's lanes,
    the fewest jumps first, then by name; None when none can be reached on the chart."""
    dist = jumps(lanes, src, 99)
    best = None
    for system, (poi, base) in stations.items():
        if system in dist and (best is None or (dist[system], system) < best[:2]):
            best = (dist[system], system, poi, base)
    return best


def fuel_short(tank, way):
    """True when a tank of `tank` cannot fly `way` jumps with room to spare (the chain's rule: 1.5 a jump and
    15 over). An unread tank or an unknown way is not judged: the engine decides, as before."""
    if tank is None or way is None:
        return False
    return tank < 1.5 * way + 15


def own_base_ids(data):
    """The base ids of our own bases (the store's `bases`), or an empty set when the store cannot be read."""
    try:
        import sqlite3
        con = sqlite3.connect('file:%s?mode=ro&immutable=1' % (Path(data) / 'store' / 'read.db'), uri=True, timeout=2.0)
        try:
            return {str(r[0]) for r in con.execute('SELECT base FROM bases') if r[0]}
        finally:
            con.close()
    except Exception:
        return set()


def no_refuel_service(answer, base, own_bases=()):
    """True when `answer` (get_base, asked while docked) is this very base, not one of ours, and lists no service
    `refuel`: the station gives no fuel whatever price and tank it shows. Anything else (not docked there, no list
    in the answer, a base of ours, whose bunker serves without the service) is not judged."""
    if not isinstance(answer, dict) or str(base) in {str(b) for b in own_bases}:
        return False
    b = answer.get('base') if isinstance(answer.get('base'), dict) else {}
    services = answer.get('services')
    return bool(base) and str(b.get('id') or '') == str(base) and isinstance(services, list) and 'refuel' not in services


def refuel_at(stop):
    """Fly to the station `stop` (nearest_fuel) and take on fuel; True when the tank rose or stands full.

    A stop that gave nothing at a station whose own answer lists no refuel service is written into the
    denied-stations file for 12 hours, which every planner reads: on 2026-12-02 eight scouts asked two such
    stations again every minute (`fuel 28 -> 28`) and made 182 of the 186 census runs not flown in an hour. A
    station that lists the service and still gave nothing (an empty wallet, a full tank) is not denied: the cause
    may be the ship's."""
    before = fuel()
    _, sid, poi, base = stop
    goal('prepare-at-station', {'systemId': sid, 'poiId': poi, 'baseId': base, 'refuel': True})
    after = fuel()
    if after is not None and before is not None and after <= before:
        raw('dock')                                     # the goal ended at the station undocked (seen 2026-11-22)
        time.sleep(10.5)
        raw('refuel')
        time.sleep(10.5)
        after = fuel()
    say(f'fuel stop at {sid} ({base}): fuel {before} -> {after}')
    try:
        if after is not None and before is not None and after <= before and no_refuel_service(raw('get_base'), base, own_base_ids(DATA)):
            mark_station_denied(DATA, base, reason=f'no refuel service (fuel {before} -> {after})')
            say(f'fuel stop at {sid} ({base}) lists no refuel service: no fuel stop for 12h')
    except Exception as e:
        say(f'fuel stop at {sid} ({base}): the check of its services failed: {type(e).__name__}: {str(e)[:80]}')
    try:
        mkt_p = DATA / 'market' / f'{base}.json'
        if (not mkt_p.is_file()) or ((time.time() - mkt_p.stat().st_mtime) > 600.0):
            ni, nm = save_station(base, sid)
            far = save_remote_books(base)
            say(f'fuel stop intel at {base}: book {ni} items, {nm} missions, {far} remote books saved (0 extra fuel)')
    except Exception:
        pass
    return after


def refuel_hops(lanes, here, target, onward, stations, tank, max_fuel, ship, fp, limit=3):
    """The fuel stations to call at, in order, so that the tank flies from `here` to `target` and `onward` jumps on to
    fuel: [] when the tank flies it as it stands, None when no chain of at most `limit` stops brings it in reach.
    Each stop is (jumps, system, poi, base), reached by fuelplan's rule (fp.fuel_short: a jump's fuel and the spare
    of the ship), the one nearest the target first, a stop at `here` only to fill a tank that is not full; at each
    stop the tank is taken as full (2026-11-25: 278 census legs refused in two hours by scouts with full tanks,
    the system farther than one tank)."""
    dist_t = fp.jumps(lanes, target, 99)
    if here not in dist_t or tank is None:
        return None
    hops, cur, fuel, filled = [], here, tank, set()
    while True:
        if not fp.fuel_short(fuel, dist_t[cur] + onward, ship=ship):
            return hops
        if len(hops) >= limit:
            return None
        reach = fp.jumps(lanes, cur, 99)
        best = None
        for system, (poi, base) in sorted(stations.items()):
            d = reach.get(system)
            if d is None or system not in dist_t or (d and fp.fuel_short(fuel, d, ship=ship)):
                continue
            if system == cur:
                if fuel >= max_fuel or system in filled:
                    continue
            elif dist_t[system] >= dist_t[cur]:
                continue
            cand = (dist_t[system], d, system, poi, base)
            if best is None or cand < best:
                best = cand
        if best is None:
            return None
        hops.append((best[1], best[2], best[3], best[4]))
        cur, fuel = best[2], max_fuel
        filled.add(cur)


def station_dock_needed(data, base_id, ship_doc, cur_fuel, now_t=None, bursar_claims=None):
    """Return True only if the scout actually needs fuel OR the station's market/mission cache is stale."""
    now_t = time.time() if now_t is None else float(now_t)
    _dp = Path(data) / 'fleet' / 'denied_stations.json'
    if base_id and _dp.is_file():
        try:
            _dd = json.loads(_dp.read_text(encoding='utf-8'))
            _rec = _dd.get(str(base_id)) if isinstance(_dd, dict) else None
            _at = float(_rec.get('at') or 0.0) if isinstance(_rec, dict) else (float(_rec) if isinstance(_rec, (int, float)) else 0.0)
            if _at > 0.0 and (now_t - _at) < 43200.0:
                return False
        except (OSError, ValueError):
            pass
    max_f = (ship_doc or {}).get('max_fuel') if isinstance(ship_doc, dict) else None
    if cur_fuel is None or not isinstance(max_f, (int, float)) or max_f <= 0 or float(cur_fuel) < 0.45 * float(max_f):
        return True
    mkt_p = Path(data) / 'market' / f'{base_id}.json'
    mis_p = Path(data) / 'missions' / f'{base_id}.json'
    mkt_age = (now_t - mkt_p.stat().st_mtime) if mkt_p.is_file() else 1e9
    mis_age = (now_t - mis_p.stat().st_mtime) if mis_p.is_file() else 1e9
    _b_lo = str(base_id or '').strip().lower()
    is_player = len(_b_lo) == 32 and all(ch in '0123456789abcdef' for ch in _b_lo)
    if bursar_claims is None:
        try:
            bc_p = Path(data) / 'fleet' / 'bursar_claims.json'
            bursar_claims = json.loads(bc_p.read_text(encoding='utf-8')) if bc_p.is_file() else {}
        except (OSError, ValueError):
            bursar_claims = {}
    has_bursar = isinstance(bursar_claims, dict) and str(base_id) in bursar_claims
    if is_player:
        # Player stations carry 0 NPC missions; never dock redundantly for mission board or fresh market
        if has_bursar and mkt_age < 600.0:
            return False
        if mkt_age < 1800.0:
            return False
        return True
    if has_bursar and mkt_age < 600.0 and mis_age < 7200.0:
        return False
    if mkt_age < 1800.0 and mis_age < 7200.0:
        return False
    return True


def fuel_stations_fast(data):
    """Fast fuel_stations using read.db (2ms) with full fallback to fuel_stations(data)."""
    db = Path(data) / 'store' / 'read.db'
    if db.is_file():
        con = None
        try:
            import sqlite3
            con = sqlite3.connect('file:%s?mode=ro&immutable=1' % db, uri=True, timeout=2.0)
            out = {}
            _dry_sys = set()
            try:
                _tdp = Path(data) / 'fleet' / 'tug_dry.json'
                if _tdp.is_file():
                    _td = json.loads(_tdp.read_text(encoding='utf-8'))
                    if isinstance(_td, dict):
                        for _rec in _td.values():
                            if isinstance(_rec, dict) and _rec.get('system'):
                                _dry_sys.add(str(_rec['system']))
            except (OSError, ValueError):
                pass
            rows = con.execute("""
                SELECT p.system, p.poi, p.base, COALESCE(st.services, ''),
                       COALESCE(st.wrecked, 0), LOWER(COALESCE(st.condition, '')),
                       COALESCE(st.empire, ''), COALESCE(st.tag, '')
                FROM places p
                LEFT JOIN stations st ON st.system = p.system AND st.name = p.name
                WHERE p.kind = 'station' AND p.base IS NOT NULL AND p.base != ''
            """).fetchall()
            _gouge_den = set()
            try:
                import fuelplan as _fp_g
                _gouge_den = _fp_g.gouge_fuel_bases(data) | _fp_g._load_denied_bases(data)
            except Exception:
                pass
            for sid, poi, base, svcs, wrecked, cond, emp, tag in rows:
                if int(wrecked or 0) != 0:
                    continue
                if str(base) in _gouge_den:
                    continue
                if str(sid) in _dry_sys and not emp:
                    continue
                s_l = str(svcs or '').lower()
                is_npc = ('_' in str(base)) and bool(emp)
                is_cltv = str(tag or '').upper() == 'CLTV'
                is_healthy_player = (not is_npc) and (not is_cltv) and ('refuel' in s_l) and cond == 'thriving'
                # A base of ours is a fuel stop only where fuelplan.owned_fuel_depots finds fuel it can give
                # (reserve at or above its floor, the base not wrecked), added below. Our tag alone is no fuel:
                # an outpost has no refuel service, and an empty or wrecked one strands whoever arrives low
                # (2026-12-01: more than half of all census runs ended short of fuel at two such outposts).
                if is_npc or is_healthy_player:
                    out.setdefault(str(sid), (str(poi), str(base)))
            try:
                import fuelplan as _fp_dep
                for _csid, _cpair in _fp_dep.cheap_public_fuel_depots(data).items():
                    out[_csid] = _cpair
                for _osid, _opair in _fp_dep.owned_fuel_depots(data).items():
                    out[_osid] = _opair
            except Exception:
                pass
            if out:
                return out
        except Exception:
            pass
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
    return fuel_stations(data)


def end_stop(stay, last_station, short, stop):
    """Where a census ends: ('stay', None) docked where it last read (--stay); ('fuel', stop) with --stay and
    docked nowhere, at the nearest station with fuel (2026-11-23: a scout refused by a foreign station, `Access
    denied`, was sent across the galaxy to Central Nexus); ('fuel-home', stop) without --stay and a tank short
    of home, fuel first and then home; else ('home', None). `stop` is nearest_fuel's answer or None."""
    if stay and last_station:
        return 'stay', None
    if not last_station and stop and (stay or short):
        return ('fuel' if stay else 'fuel-home'), stop
    return 'home', None


def home_of(ship, stations, default):
    """The station a census without --stay ends at (a dict for the goal prepare-at-station): the pilot's own home
    base, the station of the capital its empire gave it (live file `home_base`), placed by the station read that
    lists fuel (`stations`, fuel_stations); a copy of `default`, Central Nexus, when the file names none or no read
    places it (2026-11-23, queue.log ENT-259: a census without --stay sent newborns of other empires home across
    the galaxy to Central Nexus)."""
    base = ship.get('home_base') if isinstance(ship, dict) else None
    if isinstance(base, str) and base and isinstance(stations, dict):
        for system, place in stations.items():
            if isinstance(place, (tuple, list)) and len(place) == 2 and place[1] == base:
                return {'systemId': system, 'poiId': place[0], 'baseId': base, 'refuel': True}
    return dict(default)


def strongholds():
    """The systems the chart flags `stronghold` (game/map/galaxy.tsv): no census takes fuel at a pirate's station."""
    try:
        rows = [line.rstrip('\n').split('\t') for line in open(REPO / 'map' / 'galaxy.tsv', encoding='utf-8') if not line.startswith('#')]
    except OSError:
        return set()
    head = rows[0] if rows else []
    return {cell['id'] for cell in (dict(zip(head, row)) for row in rows[1:]) if 'stronghold' in str(cell.get('flags') or '')}


def ship_system():
    """The system the pilot's live file (data/fleet/ships/<pilot>.json) places it in, or None."""
    doc = load_ship_doc(DATA, pilot)
    if isinstance(doc, dict) and doc.get('system'):
        return str(doc.get('system'))
    return None


def chart():
    """({system: [lanes]}, {system: jumps from home}) from game/map/galaxy.tsv; empty when the file cannot be read."""
    lanes, home = {}, {}
    try:
        rows = [line.rstrip('\n').split('\t') for line in open(REPO / 'map' / 'galaxy.tsv', encoding='utf-8') if not line.startswith('#')]
    except OSError:
        return lanes, home
    head = rows[0] if rows else []
    for row in rows[1:]:
        cell = dict(zip(head, row))
        if cell.get('id'):
            lanes[cell['id']] = [x for x in (cell.get('lanes') or '').split(',') if x]
            home[cell['id']] = int(cell['jumps_from_home']) if str(cell.get('jumps_from_home', '')).isdigit() else None
    # Merge live read.db:lanes so scouts dynamically discover & sweep new frontier systems not yet in galaxy.tsv!
    try:
        db_l = DATA / 'store' / 'read.db'
        if db_l.is_file():
            import sqlite3
            _cl = sqlite3.connect('file:%s?mode=ro&immutable=1' % db_l, uri=True, timeout=2.0)
            try:
                for _la, _lb in _cl.execute('SELECT a, b FROM lanes'):
                    if _la and _lb:
                        if _lb not in lanes.get(_la, ()):
                            lanes.setdefault(str(_la), []).append(str(_lb))
                        if _la not in lanes.get(_lb, ()):
                            lanes.setdefault(str(_lb), []).append(str(_la))
            finally:
                _cl.close()
    except Exception:
        pass
    return lanes, home


def busy_systems():
    """The systems other pilots' census orders name now (data/fleet/orders)."""
    out = set()
    for f in (DATA / 'fleet' / 'orders').glob('*.json'):
        if f.name == ORDER.name:
            continue
        try:
            what = str(json.loads(f.read_text(encoding='utf-8')).get('what') or '')
        except (OSError, ValueError):
            continue
        if what.startswith('census '):
            out.add(what.split(' ', 1)[1])
    return out


def fuel():
    """The ship's fuel from the engine's answer for the account, or None."""
    try:
        with OPENER.open(urllib.request.Request(GATE + f'/accounts/{P}'), timeout=60) as r:
            value = ((json.loads(r.read().decode('utf-8', 'replace') or '{}').get('state') or {}).get('ship') or {}).get('fuel')
    except Exception:
        return None
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def read_system(sid):
    """Fly to `sid` and read it whole (places, creatures, pirates, stations); (read, places, creatures, last station)."""
    places = creatures = 0
    station = None
    if not goal('navigate-to-system', {'targetSystemId': sid}):
        return False, 0, 0, None
    survey = raw('survey_system') if SCANNER else None          # before get_system: a place it reveals is read too
    if survey is not None:
        say('survey: ' + (str(survey.get('message') or survey.get('result') or '') or 'answer keys ' + ','.join(sorted(survey))[:160])[:240])
    system = raw('get_system').get('system') or {}
    # Cloak only where no police fly (police_level 0 / no empire), and always drop it before the run ends: an active
    # cloak drains ~2 fuel every 20 s, and scouts left cloaked between runs burned whole tanks to 0 (2026-11-29:
    # 14 of 45 scouts stranded dry in space within half an hour).
    cloaked = False
    _pol = system.get('police_level')
    if CLOAK and ((isinstance(_pol, (int, float)) and _pol <= 0) or (_pol is None and not system.get('empire'))):
        try:
            raw('cloak', {'enable': True})
            cloaked = True
        except Exception:
            pass
    elif CLOAK and bool((raw('get_status').get('player') or {}).get('is_cloaked')):
        decloak()                                 # left cloaked by an earlier run: stop the drain in policed space
    scouting = {'system': system, 'read_at': now(), 'pois': {}}
    if survey:
        scouting['survey'] = survey
    wildlife = {'system': sid, 'read_at': now(), 'pois': {}}
    pois = [p for p in system.get('pois') or [] if isinstance(p, dict)]
    say(f'{system.get("name")}: {len(pois)} places: ' + ', '.join(f'{p.get("id")} ({p.get("type")})' for p in pois)[:400])
    for p in pois:
        if p.get('type') not in FIELDS:
            continue
        if not goal('go-to-poi', {'targetPoiId': p['id']}):
            continue
        read = raw('get_poi')
        near = raw('get_nearby')
        scouting['pois'][p['id']] = read
        found = [c for c in near.get('creatures') or [] if isinstance(c, dict)]
        species = Counter((c.get('species'), c.get('role')) for c in found)
        pirates = pirate_details(near)
        wildlife['pois'][p['id']] = {'type': p.get('type'), 'read_at': now(),
                                     'creatures': [{k: c.get(k) for k in ('species', 'name', 'role', 'hull', 'max_hull', 'in_combat')} for c in found],
                                     'pirates': near.get('pirate_count') or len(pirates), 'pirate_list': pirates, 'pilots': near.get('count') or 0}
        res = read.get('resources') or (read.get('poi') or {}).get('resources') or []
        places += 1
        creatures += len(found)
        p_cnt = int(near.get('pirate_count') or len(pirates) or 0)
        say(f'{p["id"]} ({p.get("type")}): ' + ('; '.join(f'{r.get("resource_id")} {r.get("remaining")}/{r.get("max_remaining")}' for r in res) or 'no deposit')
            + ' | creatures: ' + (', '.join(f'{n} {s} ({role})' for (s, role), n in species.most_common()) or 'none')
            + f' | pirates {p_cnt}, pilots {near.get("count") or 0}'
            + (' (' + ', '.join(f'{x.get("name")} {x.get("tier") or "?"} hull {x.get("hull")}' for x in pirates)[:200] + ')' if pirates else ''))
        if p_cnt > 0:
            say(f'pirates spotted at {sid}:{p["id"]} ({p_cnt}) -- bailing out of system immediately (scout safety)')
            try:
                raw('retreat', {}, group='spacemolt_battle')
            except Exception:
                pass
            break
    _keep_fly_mode = '--keep-flying' in sys.argv
    for p in pois:
        if p.get('type') == 'station' and p.get('base_id'):
            _bid = str(p['base_id'])
            if _keep_fly_mode and not station_dock_needed(DATA, _bid, SHIP_DOC, fuel()):
                say(f'skipping redundant dock at {_bid}: fuel healthy and market/missions fresh')
                continue
            if goal('prepare-at-station', {'systemId': sid, 'poiId': p['id'], 'baseId': _bid, 'refuel': bool(_bid not in GOUGE_FUEL_BASES)}):
                scouting['pois'][p['id']] = raw('get_poi')
                n_items, n_missions = save_station(_bid, sid)
                station = _bid
                say(f'docked at {_bid}: order book {n_items} items, board {n_missions} missions saved')
                far = save_remote_books(_bid)
                if far:
                    say(f'from {_bid}: {far} books of other stations read from afar (view_market base_id)')
            elif any(k in LAST_GOAL_ERR for k in ('access denied', 'forbidden', 'unauthorized')):
                mark_station_denied(DATA, _bid, reason=LAST_GOAL_ERR)
                say(f'cached denied station {_bid} for 12h (skipping future dock attempts)')
    write_json(DATA / 'scouting' / f'{sid}.json', scouting)
    write_json(DATA / 'wildlife' / f'{sid}.json', wildlife)
    with open(DATA / 'wildlife' / 'history.jsonl', 'a', encoding='utf-8') as fh:      # herds and deposits over time: what regrows, and how fast
        fcntl.flock(fh, fcntl.LOCK_EX)
        row = {'at': now(), 'system': sid,
               'herds': {poi: dict(Counter(c.get('species') for c in v['creatures'])) for poi, v in wildlife['pois'].items()},
               'pilots': {poi: v.get('pilots') for poi, v in wildlife['pois'].items()},
               'deposits': {poi: {r.get('resource_id'): r.get('remaining') for r in (v.get('resources') or (v.get('poi') or {}).get('resources') or [])
                                  if isinstance(r, dict)} for poi, v in scouting['pois'].items()}}
        seen = {poi: v['pirate_list'] for poi, v in wildlife['pois'].items() if v.get('pirate_list')}
        if seen:
            row['pirates'] = seen
        if survey is not None:
            row['surveyed'] = bool(survey)
        fh.write(json.dumps(row, separators=(',', ':')) + '\n')
    if cloaked:
        decloak()
    return True, places, creatures, station


def decloak():
    """Drop an active cloak (it burns fuel every tick); a ship without one answers harmlessly."""
    try:
        raw('cloak', {'enable': False})
    except Exception:
        pass


def write_row(sid, started, before, after, places, creatures, notes):
    read = before is not None and after is not None
    with open(DATA / 'routes' / 'runs.jsonl', 'a', encoding='utf-8') as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.write(json.dumps({'route': ROUTE_ID or 'census', 'kind': 'census', 'pilot': pilot,
                             'started': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(started)), 'minutes': round((time.time() - started) / 60, 1),
                             'system': sid, 'places': places, 'creatures': creatures, 'credits_before': before, 'credits_after': after,
                             'delta': after - before if read else 0, 'one_time': 0, 'notes': notes + ([] if read else ['wallet not read'])},
                            separators=(',', ':')) + '\n')


ROUTE_ID = sys.argv[sys.argv.index('--route') + 1] if '--route' in sys.argv else None
ROUTE = {}
if ROUTE_ID:
    try:
        ROUTE = json.loads((REPO / 'routes' / (ROUTE_ID + '.json')).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        ROUTE = {}
CHAIN = int(ROUTE.get('chain') or 0) if ROUTE.get('kind') == 'census' and isinstance(ROUTE.get('chain'), int) else 0
REACH = int(ROUTE.get('chain_jumps') or 2) if isinstance(ROUTE.get('chain_jumps', 2), int) else 2
_ship_f = load_ship_doc(DATA, pilot)                           # a survey scanner aboard: survey each system read
SCANNER = scanner_fitted(_ship_f) if _ship_f else False
CLOAK = cloak_fitted(_ship_f) if _ship_f else False

places = creatures_total = 0
last_station = None
done, target, legs = set(), system_id, 0
leg_started, leg_before = STARTED, WALLET_BEFORE
try:                                           # one shared, never-blocking copy for every scout thread (2026-11-29)
    import scoutcache as _scc
except Exception:
    _scc = None


def _shared(key, ttl_s, loader):
    """scoutcache.swr when available: the chart, strongholds and fuel stations are the same for every scout, and
    rebuilding them on every leg inside the GIL-saturated runhost stalled legs for minutes. Read-only results."""
    if _scc is None:
        return loader()
    try:
        return _scc.swr(key, ttl_s, loader)
    except Exception:
        return loader()


LANES, HOME_JUMPS = _shared(('census_chart', str(REPO), str(DATA)), 300.0, chart)   # the chain and the fuel check both fly by the chart
FARS = _shared(('census_strongholds', str(REPO)), 300.0, strongholds)
STATIONS = {s: v for s, v in _shared(('census_fuel_stations', str(DATA)), 60.0, lambda d=DATA: fuel_stations_fast(d)).items() if s not in FARS}
try:
    import fuelplan as _fp_owned
    OWNED_FUEL_BASES = _shared(('census_pref_fuel', str(DATA)), 60.0, lambda d=DATA, m=_fp_owned: frozenset(m.preferred_fuel_bases(d)))
    GOUGE_FUEL_BASES = _shared(('census_gouge_fuel', str(DATA)), 60.0, lambda d=DATA, m=_fp_owned: frozenset(m.gouge_fuel_bases(d)))
except Exception:
    OWNED_FUEL_BASES = set()
    GOUGE_FUEL_BASES = set()
import fuelplan as _fp
SHIP_DOC = _ship_f or load_ship_doc(DATA, pilot)
if isinstance(SHIP_DOC, dict):                                 # home: the pilot's own capital, not ours for all
    HOME = home_of(SHIP_DOC, STATIONS, HOME)
if HOME['systemId'] != 'nexus_prime':                          # the way home counts to that capital
    HOME_JUMPS = _shared(('census_home_jumps', HOME['systemId']), 300.0, lambda h=HOME['systemId'], l=LANES: jumps(l, h, 99))
# Scout fuel by what the tank really burns (2026-11-29): live drift showed Cobbles burning ~5 a jump and Absences 6
# while ship_jump_cost estimated ~2.5-3, so scouts flew out "safe" and ran dry mid-system (Altair, Bellatrix).
_MAXF_S = float(SHIP_DOC['max_fuel']) if isinstance(SHIP_DOC, dict) and isinstance(SHIP_DOC.get('max_fuel'), (int, float)) and SHIP_DOC['max_fuel'] > 0 else 0.0
_PJ = max(_fp.ship_jump_cost(SHIP_DOC), 0.055 * _MAXF_S)
_SP = max(_fp.SAFE_SPARE, _fp.ship_dock_reserve(SHIP_DOC) * 2.0, 0.15 * _MAXF_S)


def scout_fuel_short(tank, way, ship=None):
    """True when `tank` cannot fly `way` jumps plus the in-system POI legs and a dock (calibrated jump cost)."""
    if tank is None or way is None:
        return False
    return tank < _PJ * way + _SP


class _ScoutFuel:
    """fuelplan's face for refuel_hops with the calibrated rule."""
    jumps = staticmethod(_fp.jumps)
    fuel_short = staticmethod(scout_fuel_short)


HERE = ship_system()
ONWARD = nearest_fuel(LANES, system_id, STATIONS)          # where the ship takes fuel after its read
WAY = jumps(LANES, HERE, 99).get(system_id) if HERE else None
if WAY is not None:
    WAY += ONWARD[0] if ONWARD else (HOME_JUMPS.get(system_id) or 0)
TANK = fuel()
if TANK is not None and TANK <= 15:
    try:
        raw('withdraw', {'item_id': 'fuel_cell', 'quantity': 5, 'target': 'self'}, group='spacemolt_storage')
        time.sleep(10.5)
    except Exception:
        pass
    try:
        raw('refuel', {'id': 'fuel_cell', 'quantity': 5})
        time.sleep(10.5)
        TANK = fuel()
    except Exception:
        pass
if scout_fuel_short(TANK, WAY):                     # never fly out on a tank that cannot take the ship on to fuel
    ON = ONWARD[0] if ONWARD else (HOME_JUMPS.get(system_id) or 0)
    MAXF = (SHIP_DOC or {}).get('max_fuel') if isinstance((SHIP_DOC or {}).get('max_fuel'), (int, float)) else TANK
    HOPS = refuel_hops(LANES, HERE, system_id, ON, STATIONS, TANK, MAXF, SHIP_DOC, _ScoutFuel) if HERE else None
    STOP = nearest_fuel(LANES, HERE, STATIONS)
    STOPS = HOPS if HOPS else ([STOP] if STOP else [])       # a far system by the stations between, else as before
    say(f'fuel {TANK} short of {_PJ * WAY + _SP:.0f} for {system_id} and on to fuel: '
        + (f'fuel stop at {", ".join(s[1] for s in STOPS)} first' if STOPS else 'no station with fuel on the chart'))
    for STOP in STOPS:
        before_ref = TANK
        TANK = refuel_at(STOP)
        if TANK is None or before_ref is None or (TANK <= before_ref and TANK < (MAXF or 0)):
            break                                       # a stop that gave no fuel ends the way there
    if STOPS:
        HERE = ship_system() or HERE
        WAY2 = jumps(LANES, HERE, 99).get(system_id) if HERE else None
        WAY = None if WAY2 is None else WAY2 + ON
    if not STOPS or scout_fuel_short(TANK, WAY) or (TANK is not None and TANK <= 2):
        write_row(system_id, STARTED, WALLET_BEFORE, wallet(), 0, 0, [f'fuel {TANK} short for {system_id}: not flown'])
        print(f'RESULT {pilot}: {system_id}: not flown, fuel {TANK} short of the way there and on to fuel', flush=True)
        sys.exit(0)
while True:
    if target != system_id and not NO_ORDER:
        ORDER.write_text(json.dumps({'pilot': pilot, 'what': 'census ' + target, 'since': now()}), encoding='utf-8')
    ok, n_places, n_creatures, station = read_system(target)
    done.add(target)
    places += n_places
    creatures_total += n_creatures
    last_station = station
    nxt, why = None, '' if ok else f'{target} not reached'     # a row that says why it read nothing
    if ok and legs < CHAIN:
        nxt = next_system(ROUTE, target, LANES, str(DATA), busy_systems(), done, time.time(), REACH)
        if nxt:
            nxt_near = nearest_fuel(LANES, nxt, STATIONS)
            nxt_leg = nxt_near[0] if nxt_near else (HOME_JUMPS.get(nxt) or 30)
            way = jumps(LANES, target, REACH).get(nxt, REACH) + nxt_leg
            tank = fuel()
            if tank is None or scout_fuel_short(tank, way):
                say(f'next {nxt}: fuel {tank} short of {_PJ * way + _SP:.0f} for the way there and fuel: turning home')
                why, nxt = f'chain ended on fuel {tank}', None
    if not nxt:
        break
    say(f'chain: {target} read, next {nxt} ({legs + 1} of {CHAIN})')
    leg_after = wallet()
    write_row(target, leg_started, leg_before, leg_after, n_places, n_creatures, [f'chain {legs + 1} of {CHAIN}: next {nxt}'])
    leg_started, leg_before, target, legs = time.time(), leg_after, nxt, legs + 1
STAY = '--stay' in sys.argv
KEEP_FLYING = '--keep-flying' in sys.argv
_end_tank = fuel()
_end_near = None if last_station else nearest_fuel(LANES, target, STATIONS)
_end_maxf = (SHIP_DOC or {}).get('max_fuel') if isinstance((SHIP_DOC or {}).get('max_fuel'), (int, float)) else None
if STAY and KEEP_FLYING and not last_station:
    _onward_need = (_end_near[0] if _end_near else (HOME_JUMPS.get(target) or 6)) + 4
    _low_tank = (_end_tank is None) or scout_fuel_short(_end_tank, _onward_need) or (
        _end_maxf is not None and _end_maxf > 0 and float(_end_tank) < 0.35 * float(_end_maxf)
    )
    END, STOP = (('fuel', _end_near) if (_low_tank and _end_near) else ('stay', None))
else:
    END, STOP = end_stop(STAY, last_station, not last_station and scout_fuel_short(_end_tank, HOME_JUMPS.get(target)), _end_near)
if END in ('fuel', 'fuel-home'):                  # docked nowhere: the nearest station with fuel, and with --stay
    refuel_at(STOP)                               # end docked there, never sent home across the galaxy (2026-11-23)
    last_station = STOP[3] if END == 'fuel' else None
if END in ('home', 'fuel-home'):
    goal('prepare-at-station', HOME)
WALLET_AFTER = wallet()
write_row(target, leg_started, leg_before, WALLET_AFTER, n_places, n_creatures, ([why] if why else []) + ([f'chain {legs} of {CHAIN}: last'] if legs else []))
print(f'RESULT {pilot}: {", ".join(sorted(done)) if legs else system_id}: {places} places read, {creatures_total} creatures seen, station {last_station or "none"} | '
      f'credits {WALLET_BEFORE} -> {WALLET_AFTER}', flush=True)
