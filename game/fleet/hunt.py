"""Hunt grazers at one place, loot the carcasses and sell what the kills bring.

Usage: python3 -I hunt.py <pilot> <system_id> <poi> [--species a,b] [--kills N] [--minutes M]
                          [--min-bid CR] [--sell-at system:poi:base] [--max-prey-hull N]
                          [--route ID] [--keep] [--gift-to <role|pilot>]

Only creatures whose role is `grazer` are hunted (the game: prey that
does not start a fight; wildlife never joins a herd-mate's fight; hunting
is legal everywhere). A creature another pilot fights is left alone, and
when a pilot or an NPC ship is in our fight the pilot flees (posture HOLD).

What was measured (2026-11-15, starter ship Threshold):
- A fight starts at distance 6; the ship advances until its weapon reaches.
- A hurt grazer can flee and end the fight; its damage stays, so the most
  hurt one is hunted first.
- A kill leaves a carcass wreck that holds the goods (a veil-ray: 1 or 2
  verdigris curd and carapace; a belt-grazer: carapace and meat). It must be
  looted, which is refused while in a battle, and it expires 30 minutes
  after the kill. Only this pilot's own kills are looted.
- With a Pulse Laser I (10 damage, reach 3): a veil-ray of 60 hull about
  every four minutes. With a Piercing Railgun I (60 damage, reach 5, ammo):
  a belt-grazer in one fight of under a minute.
- A second ship cannot join a hunt: `engage` answers `no_battle`.
- The engine's own answer to any fight is to flee. For the hunt the
  pilot's combat mode is set to `external` (this script drives the fight
  and sends the engine a heartbeat) and back to `flee` afterwards.
- A weapon with a magazine is refilled from the same ammo in the hold
  when it runs low; without ammo the hunt ends.

Safety (the worst case is a lost ship): prey above --max-prey-hull (default
100) is never picked: a pilot-whale of 220 hull took a starter from 73 to 15
hull inside one fight, railgun or not. No fight is started under 60% hull:
the pilot goes to the station, which repairs. In a fight the pilot reads its
own hull and shield from the battle table every tick and flees under 60% hull,
or when its shield is gone while the prey still has over 40% hull. After --kills
kills (default 5) or --minutes minutes (default 40), or when no grazer is
left or the hold is full, it loots once more, docks at the station named
by --sell-at (default Central Nexus), sells every good in its hold whose
best bid there is at least --min-bid (default 50 cr). Goods another
station bids for, in a book read within the hour, stay aboard; the rest
(not its ammo) goes into its storage there. A good the reserve keeps (surplus.py: short,
or held with no unit to spare) is never sold: it is stored (rule F24). --keep skips
selling and stashing.
While it runs the pilot carries an order file (the station shows it at
work). Prints one line per step and a RESULT line, and appends one row to
data/routes/runs.jsonl under the id given by --route (default hunt-<poi>).
--alone: before every fight it looks who is at the place; where a ship that
is not ours or a pirate stands it does not fight and leaves (beyond policed
space a herd is shared with whoever comes: orders F2, never first, flee).
A route file with `"alone": "pirates"` (a circuit's hunt step: --alone-mode pirates) leaves only where a pirate or a pilot
filed hostile (game/players/h-*.md) stands, and hunts beside other strangers
(rule F13: its Admiral lifts the limit once its runs hold); a stranger who
joins the fight still makes it flee.
--step: the hunt is one step of a circuit (route_run.py, a stop's `hunt`):
the circuit's order file stands, and there is no station trip, no sale and
no row of its own; it prints a STEP line. When it leaves, the runner writes
the herd it sees into data/wildlife/ (the dispatcher's count), and the row
records the hull before, after and at its lowest.
--gift-to (a hunt route's `gift_to`: a role named in data/fleet/receivers.json,
or a pilot of ours; handover.py), with the switch data/fleet/strict-classes-on:
at the station of --sell-at nothing is sold; every good aboard but ammunition
goes into the storage there of that pilot of ours, and what the gift leaves
aboard is stored. Off, --gift-to changes nothing."""
import atexit
import calendar
import fcntl
import glob
import http.client
import json
import os
import re
import select
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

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

HOME = {'systemId': 'nexus_prime', 'poiId': 'the_core', 'baseId': 'central_nexus', 'refuel': True}
SHIPS = '/srv/collective/data/fleet/ships/'
args = sys.argv[1:]
pilot, system_id, poi = args[0], args[1], args[2]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import division                                   # noqa: E402  the division's lock: own ships only, never a pilot another program flies
division.require(pilot)
import handover                                   # noqa: E402  r22: a hunt route's gift_to (behind data/fleet/strict-classes-on)
import dispatch                                   # noqa: E402  the dispatcher's own words for a run it rests (requests ENT-369)
import fuelplan                                   # noqa: E402  fuel before setting out: the chart, the stations with fuel, the way
import mobile                                     # noqa: E402  a sell_at at a moving station: where it stands now (queue.log ENT-246)
species = set(args[args.index('--species') + 1].split(',')) if '--species' in args else None
max_kills = int(args[args.index('--kills') + 1]) if '--kills' in args else 5
max_minutes = int(args[args.index('--minutes') + 1]) if '--minutes' in args else 40
min_bid = int(args[args.index('--min-bid') + 1]) if '--min-bid' in args else 50
sell_at = args[args.index('--sell-at') + 1].split(':') if '--sell-at' in args else ['nexus_prime', 'the_core', 'central_nexus']
sell_at[0], sell_at[1], MOVED = mobile.locate(sell_at[0], sell_at[1], sell_at[2], '/srv/collective/data')
route_id = args[args.index('--route') + 1] if '--route' in args else 'hunt-' + poi
GIFT_TO = args[args.index('--gift-to') + 1] if '--gift-to' in args else ''
DEPOSIT_TARGET = 'faction' if ('--deposit' in args and args[args.index('--deposit') + 1] == 'faction') else 'self'   # r22: a hunt route's `gift_to`, the hand-over instead of the sale
STEP = '--step' in args                      # a step of a circuit: the order file, the station and the row are the circuit's
ALONE = '--alone' in args                    # no fight where a ship that is not ours stands
LOW = [100]                                  # our hull at its lowest in this run, percent
FLED = ['']                                  # why the last fight was fled: 'ship' when a ship not a creature joined it
max_prey_hull = int(args[args.index('--max-prey-hull') + 1]) if '--max-prey-hull' in args else 100
MARKET = '/srv/collective/data/market/'
ORDER = f'/srv/collective/data/fleet/orders/{pilot}.json'
RUNS = '/srv/collective/data/routes/runs.jsonl'
P = urllib.parse.quote(pilot, safe='')


def wanted_goods(market, min_bid, now, fresh=3600):
    """The goods a station's book, read within `fresh` seconds, bids `min_bid` or more for: they stay aboard for the next
    sale. A book older than that keeps nothing aboard, the rule of `requires.bid` (a stale book closes nothing): a bid of
    one unit read hours ago kept a hunter's curd aboard and closed the hunts that ask an empty hold (2026-11-16)."""
    wanted = set()
    for path in glob.glob(os.path.join(market, '*.json')):
        try:
            with open(path, encoding='utf-8') as fh:
                book = json.load(fh)
            read = calendar.timegm(time.strptime(str(book.get('read_at')), '%Y-%m-%dT%H:%M:%SZ'))
        except (OSError, ValueError, AttributeError):
            continue
        if now - read > fresh:
            continue
        wanted.update(i.get('item_id') for i in book.get('items') or []
                      if isinstance(i, dict) and isinstance(i.get('best_buy'), (int, float)) and i['best_buy'] >= min_bid and i.get('buy_quantity'))
    return wanted


def order(what):
    """Tell the station what this pilot is doing; the file is removed when the run ends."""
    os.makedirs(os.path.dirname(ORDER), exist_ok=True)
    with open(f'{ORDER}.{os.getpid()}.tmp', 'w', encoding='utf-8') as fh:
        json.dump({'pilot': pilot, 'what': what, 'since': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}, fh)
    os.replace(f'{ORDER}.{os.getpid()}.tmp', ORDER)


def order_done():
    try:
        os.remove(ORDER)
    except OSError:
        pass


def say(text):
    print(time.strftime('%H:%M:%S', time.gmtime()), pilot, text, flush=True)
    try:
        os.utime(ORDER)                           # still at it
    except OSError:
        pass


def call(method, path, body=None, timeout=900):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(GATE + path, data=data, method=method, headers={'Content-Type': 'application/json'} if data else {})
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


def goal(kind, options):
    for _ in range(3):
        status, d = call('POST', f'/accounts/{P}/goal', {'type': kind, 'options': options})
        if status == 200 and d.get('success'):
            return True
        time.sleep(15)
    say(f'goal {kind} failed: {str(d.get("message") or d.get("error"))[:120]}')
    return False


def raw(action, params=None, group='spacemolt', pilot=None):
    who = urllib.parse.quote(pilot, safe='') if pilot else P
    _, d = call('POST', f'/accounts/{who}/raw', {'toolGroup': group, 'action': action, 'params': params or {}}, timeout=120)
    return d


def body(d):
    sc = d.get('structuredContent')
    return sc if isinstance(sc, dict) else {}


def text(d):
    return d.get('result') if isinstance(d.get('result'), str) else json.dumps(d.get('structuredContent') or d)


def credits():
    return ((call('GET', f'/accounts/{P}')[1].get('state') or {}).get('credits')) or 0


def hull():
    try:
        s = json.load(open(SHIPS + pilot + '.json', encoding='utf-8'))
        return s.get('hull') or 0, s.get('max_hull') or 1
    except (OSError, ValueError):
        return 1, 1


def tank():
    """(fuel, max_fuel) of the ship now as the engine reports it, None for what it did not answer."""
    ship = (call('GET', f'/accounts/{P}')[1].get('state') or {}).get('ship') or {}
    fuel, size = ship.get('fuel'), ship.get('max_fuel')
    return (fuel if isinstance(fuel, (int, float)) else None), (size if isinstance(size, (int, float)) else None)


def ship_system():
    """The system the pilot's live file places it in, or None."""
    try:
        return str(json.load(open(SHIPS + pilot + '.json', encoding='utf-8')).get('system') or '') or None
    except (OSError, ValueError, AttributeError):
        return None


def fuel_first(game, data):
    """Before a hunt sets out (requests ENT-369): the tank weighed against the way to the place and on from it to the
    nearest station with fuel (sell_at when the chart knows none), by fuelplan's rule (1.5 a jump and 15 over); short,
    the ship takes fuel at the station with fuel nearest it first, a station that gave none passed over once. A tank
    at 90 percent or more flies as before. None when the tank holds the way (or is not read), else the run's note:
    the hunt is not flown. 2026-11-22: two
    hunters set out again from a station that sold no fuel and ran dry in space, one for three hours."""
    lanes, _home = fuelplan.chart(game)
    here = ship_system()
    far = fuelplan.strongholds(game)
    stations = {s: v for s, v in fuelplan.fuel_stations(data).items() if s not in far}
    onward = fuelplan.nearest_fuel(lanes, system_id, stations)                  # after the hunt: the nearest fuel, as census.py weighs it
    leg = onward[0] if onward else fuelplan.way(lanes, system_id, sell_at[0])
    there = fuelplan.way(lanes, here, system_id)
    way = None if there is None or leg is None else there + leg
    ship_doc = None
    try:
        import re as _re_h
        _sfn = (_re_h.sub(r'[^A-Za-z0-9_.-]', '_', str(pilot or ''))[:60] or 'pilot') + '.json'
        for _cand_fn in (_sfn, f'{pilot}.json'):
            sp = os.path.join(data, 'fleet', 'ships', _cand_fn)
            if os.path.isfile(sp):
                ship_doc = json.load(open(sp, encoding='utf-8'))
                break
    except Exception:
        ship_doc = None
    fuel, size = tank()
    if not fuelplan.fuel_short(fuel, way, ship=ship_doc) or (size and fuel is not None and fuel >= 0.9 * size):
        return None                                  # a tank about full flies as before: no stop could fill it more
    _pref_fn = getattr(fuelplan, 'preferred_fuel_bases', None)
    _pref_bases = _pref_fn(data) if callable(_pref_fn) else None
    tried = set()
    for _ in range(2):                               # a station that answered with no fuel is passed over once
        stop = fuelplan.nearest_fuel(lanes, here, stations, skip=tried, prefer_bases=_pref_bases) if here else None
        if not stop:
            break
        say(f'fuel {fuel} short of the way to {system_id} and on to {sell_at[2]} ({way} jumps): fuel stop at {stop[1]} first')
        goal('prepare-at-station', {'systemId': stop[1], 'poiId': stop[2], 'baseId': stop[3], 'refuel': True})
        after = tank()[0]
        if after is not None and fuel is not None and after <= fuel:
            raw('dock')
            raw('refuel')
            after = tank()[0]
        say(f'fuel stop at {stop[1]} ({stop[3]}): fuel {fuel} -> {after}')
        tried.add(stop[3])
        if after is not None and fuel is not None and after > fuel:
            here = stop[1]
        fuel = after
        there = fuelplan.way(lanes, here, system_id)
        way = None if there is None or leg is None else there + leg
        if not fuelplan.fuel_short(fuel, way, ship=ship_doc) or (size and fuel is not None and fuel >= 0.9 * size):
            return None
    return f'fuel {fuel} short for {system_id} and on to fuel ({way} jumps)' + dispatch.FUEL_NOT_FLOWN


def cargo():
    _, d = call('GET', f'/accounts/{P}/state/cargo')
    return {r.get('item_id'): r.get('quantity') or 0 for r in (d if isinstance(d, list) else []) if isinstance(r, dict)}


COMBAT = ['']                                # the combat mode this run set last and the engine took


def combat_mode(mode):
    status, d = call('PATCH', f'/accounts/{P}/combat-mode', {'mode': mode}, timeout=30)
    say(f'combat mode {mode}: {status} {json.dumps(d)[:80]}')
    if status == 200:
        COMBAT[0] = mode
    return status == 200


def flee_on_leave():
    """At the run's end (atexit): a run that set the combat mode `external` and did not set it back (told to stop
    inside a goal or a fight, a crash) gives the engine back its own answer to a fight, `flee`. In `external` the
    engine waits for this script to drive a fight, and a ship left in it with no run neither fights nor flees until
    the next run (2026-11-23). A run killed with its worker sets nothing: this is what a stop does better."""
    if COMBAT[0] == 'external':
        combat_mode('flee')


def reload_if_low(floor=1):
    """Fill the magazine of every ammo weapon that holds `floor` rounds or fewer, from the same ammo in the hold."""
    for m in body(raw('get_ship')).get('modules') or []:
        if isinstance(m, dict) and m.get('magazine_size') and (m.get('current_ammo') or 0) <= floor:
            ammo = m.get('loaded_ammo_id') or next((i for i in cargo() if i.endswith(('_slug_case', '_rounds_box', '_missiles', '_pack', '_shot', '_rounds'))), None)
            if ammo and cargo().get(ammo):
                d = raw('reload', {'weapon_instance_id': m.get('module_id'), 'ammo_item_id': ammo}, group='spacemolt_battle')
                say(f'reload {m.get("type_id")} with {ammo} ({m.get("current_ammo")} left): {text(d)[:80] if "error" in d else "ok"}')
            else:
                say(f'{m.get("type_id")}: {m.get("current_ammo")} rounds and no ammo in the hold')
                return False
    return True


def kept_goods(data, root):
    """{item: units} the reserve keeps and has none of to spare (surplus.py: short, or held with no surplus unit, a good
    held back for another recipe included; the rule of fill.kept_items): the hunt stores them and never sells them
    (rule F24). {} when the reserve cannot be read: then nothing is kept back by it. 2026-11-17: four hunt runs sold 13
    superfluid vials and a scout hunt 6 caustic sacs that the reserve held back (errors.log ENT-095 and after)."""
    try:
        import surplus
        res = surplus.surplus(data, root)
        return {r['id']: (r.get('short') or 0) or (r.get('reserved') or 0) for r in res['rows']
                if (r.get('short') or 0) > 0 or ((r.get('reserved') or 0) > 0 and (r.get('surplus') or 0) <= 0)}
    except Exception:                                   # noqa: BLE001  no reserve read: nothing is kept back by it
        return {}


def saleable(held, kept, ammo):
    """The goods of the hold the sale may offer: not the ship's ammo, not what the reserve keeps."""
    return {item: qty for item, qty in held.items() if item not in ammo and item not in kept}


LOOTED = set()


def loot_own():
    """Loot the carcasses this pilot killed here (never another's). Returns how many new ones there were."""
    new = 0
    for w in body(raw('wrecks', group='spacemolt_salvage')).get('wrecks') or []:
        if not isinstance(w, dict) or w.get('killer_name') != pilot or w.get('id') in LOOTED:
            continue
        if w.get('cargo'):
            d = raw('loot', {'wreck_id': w['id']}, group='spacemolt_salvage')
            time.sleep(10)
            if 'error' in d:
                say(f'loot refused: {str(d.get("error"))[:100]}')
                continue
        LOOTED.add(w['id'])
        new += 1
    return new


fitted_ammo = handover.fitted_ammo               # requests ENT-345, ENT-352: the rule's one home is handover.py
catalog_items = handover.catalog_items


def ammo_ids():
    return fitted_ammo(body(raw('get_ship')).get('modules') or [], catalog_items(os.path.join(os.path.dirname(os.path.dirname(MARKET)), 'catalog')))


REACH = [None]                               # the shortest reach among the weapons that can fire (fire_reach_now)


def fire_reach_now():
    """Read where this ship must close to: handover.fire_reach over the ship's modules, the catalog and the hold
    (errors.log ENT-198: an empty launcher held the autocannons out of reach). None keeps the game's own reach."""
    try:
        REACH[0] = handover.fire_reach(body(raw('get_ship')).get('modules') or [],
                                       catalog_items(os.path.join(os.path.dirname(os.path.dirname(MARKET)), 'catalog')), cargo())
    except Exception:                        # noqa: BLE001  a reading that fails leaves the game's own reach
        REACH[0] = None
    return REACH[0]


def foreign_ranched(c):
    """A creature another faction ranches carries that faction's tag in its name
    ('[HEXC] Patina-Grazer'): its owner's livestock, never our prey (2026-11-23: a
    drone hunted a partner's ranched grazers at the partner's base and was destroyed
    by their pilot). Our own tag stays huntable."""
    name = str(c.get('name') or '')
    return name.startswith('[') and not name.startswith('[CLTV]')


def ranch_keep(route_file, default=2):
    """Minimum healthy breeders left alive in a shoal so natural regrowth stays at maximum sustainable yield (rule F38)."""
    try:
        with open(route_file, encoding='utf-8') as fh:
            val = json.load(fh).get('keep_herd')
            return max(0, int(val)) if isinstance(val, (int, float)) and not isinstance(val, bool) else default
    except (OSError, ValueError, AttributeError):
        return default


def alone_mode(route_file):
    """How a hunt with --alone judges a place: 'pirates' when its route file says `"alone": "pirates"` (it leaves only
    for a pirate or a pilot of the hostile list), else 'strangers' (it leaves for every ship that is not ours). A file
    that is missing or unreadable keeps the strict rule."""
    try:
        with open(route_file, encoding='utf-8') as fh:
            return 'pirates' if json.load(fh).get('alone') == 'pirates' else 'strangers'
    except (OSError, ValueError, AttributeError):
        return 'strangers'


def hostile_names(folder):
    """The usernames of the pilots filed hostile: the line `username:` of each game/players/h-*.md."""
    names = set()
    for path in glob.glob(os.path.join(folder, 'h-*.md')):
        try:
            with open(path, encoding='utf-8') as fh:
                for line in fh:
                    if line.startswith('username:'):
                        names.add(line.split(':', 1)[1].strip())
                        break
        except OSError:
            continue
    return names


def leave_reason(near, own, mode, hostile, ignore_tags=()):
    """(what to say, the run's note) when a hunt with --alone leaves the place without a fight, or None. A pirate always
    makes it leave; in mode 'strangers' every ship that is not ours (and not an ignored partner tag) does, in mode
    'pirates' only a pilot of the hostile list. 61 of 161 drone hunts left for a stranger who never fired (2026-11-17)."""
    ign = {str(t).strip().upper() for t in (ignore_tags or ()) if str(t).strip()}
    others = sorted(
        str(row.get('username'))
        for row in (near.get('nearby') or [])
        if isinstance(row, dict) and row.get('username') and row.get('username') not in own
        and (not ign or str(row.get('faction_tag') or row.get('tag') or '').strip().upper() not in ign)
    )
    pirates = near.get('pirate_count') or 0
    if pirates:
        return 'pirates %s here, strangers %s' % (pirates, others[:4]), 'left: a pirate was at the place'
    if mode == 'pirates':
        bad = [n for n in others if n in hostile]
        return ('a pilot of the hostile list here: %s' % bad[:4], 'left: a pilot of the hostile list was at the place') if bad else None
    return ('not alone here: %s' % others[:4], 'left: a ship that is not ours was at the place') if others else None


def own_names():
    """The pilots of our fleet; an unreadable fleet file counts every pilot as a stranger (the hunt then leaves)."""
    try:
        return {s.get('name') for s in json.load(open('/srv/collective/data/fleet/fleet.json', encoding='utf-8')).get('ships') or []}
    except (OSError, ValueError):
        return set()


def save_herd(near):
    """Write the creatures of this place, as the runner sees them now, into the wildlife file the dispatcher counts from."""
    if not isinstance(near, dict) or near.get('poi_id') not in (None, poi) or not isinstance(near.get('creatures'), list):
        return
    path = f'/srv/collective/data/wildlife/{system_id}.json'
    try:
        wild = json.load(open(path, encoding='utf-8'))
    except (OSError, ValueError):
        wild = {'system': system_id, 'pois': {}}
    if not isinstance(wild.get('pois'), dict):
        wild['pois'] = {}
    place = wild['pois'].setdefault(poi, {})
    place.update({'read_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'source': 'hunt runner, on leaving',
                  'creatures': [{k: c.get(k) for k in ('species', 'name', 'role', 'hull', 'max_hull', 'in_combat')} for c in near['creatures'] if isinstance(c, dict)],
                  'pirates': near.get('pirate_count') or 0, 'pilots': near.get('count') or 0})
    try:
        tmp = f'{path}.{os.getpid()}.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(wild, fh, separators=(',', ':'))
        os.replace(tmp, path)
    except OSError as e:
        say(f'herd not written: {e}')


def in_battle():
    st = raw('status', group='spacemolt_battle')
    return bool(body(st).get('is_participant')), text(st)


def after_fight(fled_for):
    """(stop, note) once a fight ended: a ship that joined our fight (a pilot or an NPC ship, not a creature) ends the
    hunt at this place for the run. 2026-11-23 16:44 to 16:51 UTC: a hunter fled when a pilot joined its fight, came
    back to the same herd within two minutes, and was destroyed in the second battle (admirals.log ENT-110)."""
    if fled_for == 'ship':
        return True, 'left: a ship joined the fight'
    return False, ''


def opposing_ship_in_battle(cells, pilot, own_names_set=None):
    """Game-theory +EV PvE battle check: return True ONLY when a hostile/opposing non-creature ship is in the fight.
    In SpaceMolt wildlife hunts, non-CLTV players on the SAME battle side (`c[2] == own_side`) fight the creature
    co-operatively with zero friendly fire -- staying captures free DPS and loot (+EV). Flee ONLY when:
      1. A hostile NPC (`pirate` / `police`) is present, OR
      2. A non-creature combatant is on an OPPOSING side (`c[2] != own_side`), OR
      3. A non-creature combatant is explicitly targeting our pilot (`c[9] == pilot`).
    """
    own = next((c for c in cells if len(c) > 9 and c[0] == pilot), None)
    own_side = str(own[2]).strip() if (own and len(own) > 2) else ''
    own_set = own_names_set or set()
    for c in cells:
        if len(c) <= 9:
            continue
        cname, ckind, cside = str(c[0]), str(c[1]).lower(), str(c[2]).strip()
        ctarget = str(c[9]).strip()
        if ckind == 'creature' or cname == pilot:
            continue
        if ckind in ('pirate', 'police'):
            return True
        if own_side and cside and cside != own_side:
            return True
        if ctarget == pilot and (not own_set or cname not in own_set):
            return True
        if not own_side and ckind != 'player':
            return True
    return False


def fight():
    """Drive the running battle to its end: close in, fire, flee in time. True when it ended."""
    for tick in range(90):                           # at most 15 minutes for one fight
        beat = call('POST', f'/accounts/{P}/combat-heartbeat', {}, timeout=20)[0]   # or the engine flees for us after 50 s
        if tick == 0 and beat != 200:
            say(f'combat heartbeat answered {beat}')
        mine, t = in_battle()
        if not mine:
            return True
        if tick % 3 == 2:
            reload_if_low(0)
        if tick % 6 == 0:
            fire_reach_now()
        if tick % 6 == 0:
            say('battle: ' + ' / '.join(row for row in t.splitlines() if '\t' in row and not row.startswith('player\t'))[:400])
        cells = [c for c in (row.split('\t') for row in t.splitlines()) if len(c) > 9 and c[0] != 'player']
        kinds = [c[1] for c in cells]
        pct = lambda value: int(value.rstrip('%')) if value.rstrip('%').isdigit() else 100
        own = next((c for c in cells if c[0] == pilot), None)
        own_hull, own_shield = (pct(own[6]), pct(own[7])) if own else (100, 100)       # the battle's own figures: fresh every tick
        LOW[0] = min(LOW[0], own_hull)
        prey_hull = max([pct(c[6]) for c in cells if c[1] == 'creature'] or [0])
        if own_hull < 40 or (own_hull < 55 and own_shield < 10 and prey_hull > 60):
            say(f'hull {own_hull}%, shield {own_shield}%, prey {prey_hull}%: fleeing')
            raw('stance', {'stance': 'flee'}, group='spacemolt_battle')
        elif opposing_ship_in_battle(cells, pilot, OWN):
            # Hostile NPC (pirate/police) or opposing-side / targeting non-CLTV combatant: flee immediately (+EV survival).
            # Co-op non-CLTV players on our own PvE side (c[2] == own_side) provide free DPS with zero friendly fire: stay and finish kill!
            say('not a hunt any more (hostile/opposing ship in fight): fleeing | ' + ' / '.join(row for row in t.splitlines() if '\t' in row)[:300])
            raw('stance', {'stance': 'flee'}, group='spacemolt_battle')
            FLED[0] = 'ship'
        else:
            # close in: a battle starts at distance 6 and a Pulse Laser I reaches 3
            # and an empty launcher (reach 6) must not hold autocannons (reach 2) out of their reach (errors.log ENT-198):
            # close to the shortest reach among the weapons that can fire (fire_reach_now), else the game's own
            reach = re.search(r'Max weapon reach: (\d+)', t)
            limit = REACH[0] if REACH[0] else (int(reach.group(1)) if reach else None)
            dist = [int(c[5]) for c in (row.split('\t') for row in t.splitlines()) if len(c) > 5 and c[1] == 'creature' and c[5].isdigit()]
            if limit and dist and min(dist) > limit:
                d = raw('advance', {}, group='spacemolt_battle')
                if tick < 2:
                    say('advance to reach %d: ' % limit + text(d)[:200].replace('\n', ' / '))
        time.sleep(10)
    say('the fight did not end in 15 minutes: fleeing and stopping')
    raw('stance', {'stance': 'flee'}, group='spacemolt_battle')
    return False


before_credits, before_cargo = credits(), cargo()
HULL_BEFORE, OWN, notes = hull()[0], own_names(), []
GAME = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALONE_MODE = alone_mode(os.path.join(GAME, 'routes', route_id + '.json')) if ALONE and not STEP else 'strangers'
if ALONE and '--alone-mode' in args and args.index('--alone-mode') + 1 < len(args):
    _am = str(args[args.index('--alone-mode') + 1]).strip().lower()
    if _am in ('pirates', 'strangers'):
        ALONE_MODE = _am                     # honor explicit --alone-mode for both circuit steps and hunt_net
IGNORE_TAGS = {t.strip().upper() for t in args[args.index('--ignore-tags') + 1].split(',') if t.strip()} if ('--ignore-tags' in args and args.index('--ignore-tags') + 1 < len(args)) else set()
KEEP_HERD = int(args[args.index('--keep-herd') + 1]) if '--keep-herd' in args else ranch_keep(os.path.join(GAME, 'routes', route_id + '.json'), 2)
HOSTILE = hostile_names(os.path.join(GAME, 'players')) if ALONE_MODE == 'pirates' else set()
if ALONE:
    say('alone: leaves for ' + ('a pirate or a pilot of the hostile list (%d filed)' % len(HOSTILE) if ALONE_MODE == 'pirates' else 'every ship that is not ours'))
if in_battle()[0]:                           # 2026-11-23: 'external' ends the engine's flight from a fight the run before left
    say('in a battle at the start: fleeing before anything else')
    raw('stance', {'stance': 'flee'}, group='spacemolt_battle')
    for _ in range(30):                      # up to 5 minutes, a tick each
        time.sleep(10)
        if not in_battle()[0]:
            break
    else:
        sys.exit('still in a battle after 5 minutes of flight: no hunt (combat mode left at flee)')
START_HULL = hull()                          # two newborns lost 2026-11-23: five two-minute runs from 50 to 3 percent hull
REPAIR_FIRST = START_HULL[0] < START_HULL[1] * 0.6
if REPAIR_FIRST:
    notes.append(f'hull {START_HULL[0]}/{START_HULL[1]} at the start: no hunt, to the station for repair')
    say(notes[-1])
if not combat_mode('external'):
    sys.exit('the engine did not take the combat mode; no hunt')
kills, started, hunt_minutes = 0, time.time(), 0.0
if not STEP and '--no-order' not in args:
    order('hunt ' + route_id)
    atexit.register(order_done)
atexit.register(flee_on_leave)                # the last registered runs first: the mode is set back before the order ends
AMMO = ammo_ids()
SHORT = None if STEP else fuel_first(GAME, os.path.dirname(os.path.dirname(MARKET)))   # requests ENT-369: never out on a dry tank
if SHORT:
    say(SHORT)
    notes.append(SHORT)
if not SHORT and not REPAIR_FIRST and goal('navigate-to-system', {'targetSystemId': system_id}) and goal('go-to-poi', {'targetPoiId': poi}):
    arrived = time.time()
    left = loot_own()                                # carcasses of ours from an earlier run, if any
    if left:
        say(f'{left} carcass(es) of ours were still here: looted')
    while kills < max_kills and time.time() - started < max_minutes * 60:
        held = cargo()
        h, m = hull()
        if h < m * 0.6:
            say(f'hull {h}/{m}: no further fight, to the station for repair')
            break
        if not reload_if_low():
            break
        if in_battle()[0]:
            say('already in a battle: taking it up')
        else:
            near = body(raw('get_nearby'))
            why = leave_reason(near, OWN, ALONE_MODE, HOSTILE, IGNORE_TAGS) if ALONE else None
            if why:
                say(why[0] + ': no fight, leaving')
                notes.append(why[1])
                break
            ranched = [c for c in near.get('creatures') or [] if isinstance(c, dict) and foreign_ranched(c)]
            prey = [c for c in near.get('creatures') or [] if isinstance(c, dict) and c.get('role') == 'grazer' and not c.get('in_combat')
                    and not foreign_ranched(c)
                    and (species is None or c.get('species') in species) and (c.get('max_hull') or c.get('hull') or 0) <= max_prey_hull]
            if not prey and species is not None:
                # Fallback: if target species is already in combat/wiped, hunt another safe free grazer at this same POI (0 extra fuel)
                alt_prey = [c for c in near.get('creatures') or [] if isinstance(c, dict) and c.get('role') == 'grazer' and not c.get('in_combat')
                            and not foreign_ranched(c) and (c.get('max_hull') or c.get('hull') or 0) <= max_prey_hull]
                if len(alt_prey) > max(0, KEEP_HERD):
                    prey = alt_prey
                    say(f'target species busy/gone; switching to fallback grazer at same POI ({len(prey)} safe targets)')
            if not prey:
                say(f'no free grazer here (creatures listed: {near.get("creature_count")}; another faction ranches {len(ranched)})')
                if ranched and 'foreign ranch left alone' not in notes:
                    notes.append('foreign ranch left alone')
                break
            hurt = [c for c in prey if (c.get('hull') or 0) < (c.get('max_hull') or c.get('hull') or 0)]
            if not hurt and KEEP_HERD > 0 and len(prey) <= KEEP_HERD:
                say(f'ranch floor: leaving {len(prey)} healthy grazers so the shoal regrows fast (keep_herd={KEEP_HERD})')
                if 'ranch floor kept' not in notes:
                    notes.append('ranch floor kept')
                break
            target = min(hurt or prey, key=lambda c: (c.get('hull') or 0, str(c.get('creature_id'))))   # the most hurt one: its damage stays
            for _ in range(6):
                d = raw('hunt', {'target_id': target['creature_id']})
                if 'action_pending' not in text(d):
                    break
                time.sleep(10)                                         # an earlier command is still queued for the next tick
            say(f'hunt {target.get("name")} (hull {target.get("hull")})' + (': ' + text(d)[:120] if 'error' in text(d)[:40] else ''))
            time.sleep(10)
            if not in_battle()[0]:
                continue
        FLED[0] = ''
        ended = fight()
        stop, why_stop = after_fight(FLED[0])
        if stop:
            say(why_stop + ': no further fight here this run')
            if why_stop not in notes:
                notes.append(why_stop)
            break
        if not ended:
            break
        time.sleep(3)
        new = loot_own()
        now = cargo()
        gain = {k: v - held.get(k, 0) for k, v in now.items() if v - held.get(k, 0) > 0}
        h, m = hull()
        if new:
            kills += new
            say(f'kill {kills} after {(time.time() - arrived) / 60:.1f} min at the place: {gain or "an empty carcass"} | hull {h}/{m}, hold {sum(now.values())}')
        if sum(now.values()) >= 60:
            break
    if not in_battle()[0]:
        kills += loot_own()                          # nothing of ours is left behind
        save_herd(body(raw('get_nearby')))           # the herd as we leave it: what the dispatcher counts for the next hunter
    hunt_minutes = (time.time() - arrived) / 60
combat_mode('flee')
goods = {k: v - before_cargo.get(k, 0) for k, v in cargo().items() if v - before_cargo.get(k, 0) > 0}
say(f'goods from this hunt: {goods}')
if STEP:
    print(f'STEP {pilot}: kills {kills} in {hunt_minutes:.0f} min at {poi} | goods {goods} | lowest hull {LOW[0]}% | {"; ".join(notes) or "no notes"}', flush=True)
    sys.exit(0)
sold = {}
if MOVED:
    say(MOVED)
_sell_pref_fn = getattr(fuelplan, 'preferred_fuel_bases', None)
_sell_pref = _sell_pref_fn(os.path.dirname(os.path.dirname(MARKET))) if callable(_sell_pref_fn) else set()
_f0, _sz0 = tank()
_want_refuel = bool(sell_at[2] in _sell_pref or sell_at[0] in _sell_pref or not _sz0 or _f0 is None or float(_f0) < float(_sz0) * 0.55)
DOCKED = not SHORT and goal('prepare-at-station', {'systemId': sell_at[0], 'poiId': sell_at[1], 'baseId': sell_at[2], 'refuel': _want_refuel})
if DOCKED and _want_refuel:                          # requests ENT-369: a sell_at that sold no fuel is said, and the dispatcher rests the pair
    FUEL, SIZE = tank()
    if fuelplan.refuelled_short(FUEL, SIZE):
        raw('refuel')
        time.sleep(11)
        FUEL, SIZE = tank()
    if fuelplan.refuelled_short(FUEL, SIZE):
        say(f'{dispatch.NO_FUEL_AT_SELL} {sell_at[2]}: tank {FUEL}/{SIZE} after its refuel')
        notes.append(f'{dispatch.NO_FUEL_AT_SELL} {sell_at[2]}: tank {FUEL}/{SIZE}')
if DOCKED and '--keep' not in args:
    items = [i for i in (body(raw('view_market', group='spacemolt_market')).get('items') or []) if isinstance(i, dict)]
    if items:
        rows = [{k: i.get(k) for k in ('item_id', 'item_name', 'category', 'best_buy', 'best_buy_qty', 'buy_quantity', 'best_sell', 'best_sell_qty', 'sell_quantity')} for i in items]
        tmp = f'{MARKET}{sell_at[2]}.json.{os.getpid()}.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump({'base': sell_at[2], 'system': sell_at[0], 'read_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                       'source': 'view_market, own ship docked', 'items': rows}, fh, separators=(',', ':'))
        os.replace(tmp, f'{MARKET}{sell_at[2]}.json')
    book = {i.get('item_id'): i for i in items}
    KEPT = kept_goods(os.path.dirname(os.path.dirname(MARKET)), os.path.dirname(GAME))
    for item in sorted(set(cargo()) & set(KEPT)):
        say(f'{item}: kept for the reserve (surplus.py: no unit to spare): stored, not sold')
    if GIFT_TO and handover.on():                    # r22: with data/fleet/strict-classes-on the goods go to a pilot of ours, nothing is sold
        handed = handover.give(raw, cargo, say, time.sleep, pilot, sell_at[2], {'to': GIFT_TO, 'items': 'all', 'source': 'cargo'}, None, route_id)
        print(handed['line'], flush=True)
        notes += [handed['note']] if handed['note'] else []
        KEPT = dict(KEPT, **{item: qty for item, qty in cargo().items() if qty})   # what the gift left aboard is stored below, never sold
    _hunt_fair = {}
    try:
        import market_guard as _mg_hunt
        _hunt_fair = _mg_hunt.load_fair_price_map_readonly(os.path.dirname(os.path.dirname(MARKET)))
    except Exception:
        _mg_hunt = None
    _hunt_cat = {}                                   # catalog values: the floor tells a collapsed reference from a trusted one
    if _mg_hunt is not None:
        try:
            _hunt_cat = _mg_hunt.load_catalog_values(os.path.dirname(os.path.dirname(MARKET))) or {}
        except Exception:
            _hunt_cat = {}
    for item, qty in saleable(cargo(), KEPT, AMMO).items():
        row = book.get(item) or {}
        bid = row.get('best_buy') or 0
        ask = row.get('best_sell') or 0
        depth = row.get('best_buy_qty') if isinstance(row.get('best_buy_qty'), (int, float)) else (row.get('buy_quantity') or 0)   # at the best price: `buy_quantity` is the total of all levels
        _frec = _hunt_fair.get(item) if isinstance(_hunt_fair, dict) else None
        _fv = float(_frec.get('fair_price') if isinstance(_frec, dict) else (_frec or 0.0))
        _eff_min = min_bid
        if _mg_hunt is not None and _fv >= 10.0:
            _eff_min = max(_eff_min, _mg_hunt.safe_sell_floor(item, bid, ask, _fv, min_ratio=0.65, fair_floor_ratio=0.72, catalog_value=float(_hunt_cat.get(item) or 0.0)))
        if isinstance(bid, (int, float)) and bid >= _eff_min and depth:
            n = min(qty, depth)
            c0 = credits()
            raw('sell', {'item_id': item, 'quantity': n})
            time.sleep(11)
            sold[item] = (n, bid, credits() - c0)
        elif item in goods or (_fv >= 10.0 and bid < _eff_min):
            say(f'{item}: best bid here {bid} x {depth} (floor {_eff_min}): kept')
    wanted = wanted_goods(MARKET, min_bid, time.time()) - set(KEPT)   # goods a station bids for, read within the hour, stay aboard for the next sale; what the reserve keeps is stored
    stashed = {}
    for item, qty in cargo().items():                # the rest goes into storage here: the hold is free for the next hunt
        if item not in AMMO and item not in wanted:
            res_dep = raw('deposit', {'item_id': item, 'quantity': qty, 'target': DEPOSIT_TARGET, 'source': 'cargo'}, group='spacemolt_storage')
            if 'error' in res_dep and DEPOSIT_TARGET == 'faction':
                res_dep = raw('deposit', {'item_id': item, 'quantity': qty, 'target': 'self', 'source': 'cargo'}, group='spacemolt_storage')
            if 'error' not in res_dep:
                stashed[item] = qty
            time.sleep(11)
    if stashed:
        say(f'stored at {sell_at[2]}: {stashed}')
after = credits()
if not (before_credits and after) and 'wallet not read' not in notes:      # a wallet is never 0: the engine did not answer at one end
    notes.append('wallet not read')
try:
    os.makedirs(os.path.dirname(RUNS), exist_ok=True)
    with open(RUNS, 'a', encoding='utf-8') as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.write(json.dumps({'route': route_id, 'kind': 'hunt', 'pilot': pilot, 'started': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(started)),
                             'minutes': round((time.time() - started) / 60, 1), 'credits_before': before_credits, 'credits_after': after,
                             'delta': after - before_credits if before_credits and after else 0, 'one_time': 0, 'kills': kills, 'goods': goods, 'sold': {k: list(v) for k, v in sold.items()},
                             'hull_before': HULL_BEFORE, 'hull_after': hull()[0], 'lowest_hull_pct': LOW[0], 'notes': notes}, separators=(',', ':')) + '\n')
except OSError as e:
    say(f'run row not written: {e}')
print(f'RESULT {pilot}: kills {kills} in {hunt_minutes:.0f} min at {poi} | goods {goods} | sold at {sell_at[2]} (units, bid, credits received) {sold} '
      f'| credits {before_credits} -> {after} ({after - before_credits:+d}) | whole trip {(time.time() - started) / 60:.0f} min | lowest hull {LOW[0]}%{" | " + "; ".join(notes) if notes else ""}', flush=True)
