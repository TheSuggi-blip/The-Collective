#!/usr/bin/env python3
"""mine.py -- one pilot mines at one field for a set time, through the engine's mining loop.

WHAT: starts the engine's mining loop (mine until the hold is full, fly to the
      station, put the ore into the pilot's storage there, fly back), lets it
      run for --minutes, stops it, and waits until the pilot is docked or still.
      Mining trains the Mining skill and flying trains Piloting; the ore stays
      in storage for crafting or a later sale. With --sell-items the run ends
      with a sale: the pilot docks at the station, sells the named goods from
      its hold and from its storage there into the bids that stand at the
      named price or more (the book is read before every sale, and no unit
      goes under the price), and puts the rest of its hold into storage.
      Without it, a run that ends with more than five units aboard docks at
      the station and stores them, so the next empty_hold route opens.
RULES:
  - Stops at once when data/fleet/STOP appears.
  - Told to stop (the run host's stop file or its end, a signal), the run ends whole: it stops the engine's
    loop and writes its row with the reason in the notes; it sells and stores nothing, because whoever stopped
    it wants the ship now. 2026-11-17: eight stopped runs left their loops running and wrote no row.
  - The loop is the engine's: this script only starts and stops it and keeps the
    pilot's order file fresh, so the dispatcher gives the pilot nothing else.
WHY:  a ship without paying work still earns skill, and its ore feeds the workshop.

USAGE:
  mine.py <pilot> <system:poi> <system:poi:base> [--minutes M] [--sell-items item:min_price,...] [--route ID] [--deposit faction]
          [--gift <JSON>]

With --deposit faction the engine's loop and the last load go into the faction's storage at the station (an
outpost of ours has no personal storage; the route field `"deposit": "faction"`).

With --gift (the route field `gift`: a receiver's word, or {"to", "items", "source", "keep"}; handover.py) and the
switch data/fleet/strict-classes-on, the run ends with a hand-over instead of a sale: the pilot docks at the
station, stores its hold and gives the goods into the storage there of the pilot of ours the gift names (a role
through data/fleet/receivers.json); nothing is sold. A refused gift leaves them in its own storage. Off, --gift
changes nothing.

Writes one row to data/routes/runs.jsonl (minutes, credits before and after, ore mined).
The wallet is read from the engine's answer for the account (state.credits), the ore
from the collector's file of the ship (stats.ore_mined). A run that could not read its
wallet carries the note `wallet not read`: it says nothing about credits.
Stdlib only. ASCII only.
"""

import atexit
import fcntl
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

GATE = os.environ.get("FLEET_GATE", "http://172.30.0.32:7580")
DATA = os.environ.get("FLEET_DATA_ROOT", "/srv/collective/data")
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
                raise TimeoutError("timed out")
        return super().getresponse()


class ListeningHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(ListeningConnection, req)


LISTENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), ListeningHandler())     # the goals' opener


def credits_of(account):
    """The wallet in the engine's answer for one account, or None when the answer holds none."""
    value = ((account or {}).get("state") or {}).get("credits")
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def ore_of(ship):
    """Units mined so far in the collector's file of one ship, or None when it holds no count."""
    value = ((ship or {}).get("stats") or {}).get("ore_mined")
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


DOCK_TRIES = 10                # tries of the dock goal before a sale, 30 s apart: about five minutes


def settled(call, quoted, tries=20, pause=15):
    """Waits until the engine shows neither an executing goal nor a running job for the account; False when it never did."""
    for _ in range(tries):
        account = call("GET", "/accounts/" + quoted)[1]
        if not (account.get("hasExecutingGoal") or account.get("hasRunningJob")):
            return True
        time.sleep(pause)
    return False


def sell_at_station(call, say, quoted, station, wanted, notes, target="self"):
    """Dock at the route's station; sell each wanted (item, min_price) from the hold, then from the storage there, into the
    bids at min_price or more; store the rest of the hold. Returns {item: [units, credits]}."""
    def raw(action, params, group="spacemolt"):
        return call("POST", "/accounts/%s/raw" % quoted, {"toolGroup": group, "action": action, "params": params})[1]

    def content(answer):
        found = answer.get("structuredContent") if isinstance(answer, dict) else None
        return found if isinstance(found, dict) else {}

    def hold():
        rows = call("GET", "/accounts/%s/state/cargo" % quoted)[1]
        return {r.get("item_id"): r.get("quantity") or 0 for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)}

    last = ""
    for attempt in range(DOCK_TRIES):
        if attempt in (0, DOCK_TRIES // 2):
            settled(call, quoted)                        # a goal or a job still in flight refuses the dock goal
        status, answer = call("POST", "/accounts/%s/goal" % quoted, {"type": "prepare-at-station", "options": {
            "systemId": station[0], "poiId": station[1], "baseId": station[2], "refuel": True}}, timeout=900)
        if status == 200 and answer.get("success"):
            break
        last = "%s %s" % (status, " ".join(str(answer.get("error") or answer.get("message") or answer).split())[:90])
        say("dock for the sale, try %d of %d: %s" % (attempt + 1, DOCK_TRIES, last))
        if "in_battle" in last.lower().replace(" ", "_"):     # the engine's flee mode leaves the battle stance as it was (requests ENT-090)
            raw("stance", {"stance": "flee"}, "spacemolt_battle")
            say("in a battle: stance flee")
        time.sleep(30)
    else:
        notes.append("not docked for the sale: " + last)   # the engine's last answer: the cause is in the record
        return {}
    wallet = lambda: credits_of(call("GET", "/accounts/" + quoted)[1]) or 0
    sold = {}
    for item, floor in wanted:
        for _ in range(4):                               # the hold first, then the storage; the book is read before every sale
            stored = {str(i.get("item_id")): int(i.get("quantity") or 0)
                      for i in content(raw("view", {"station_id": station[2]}, "spacemolt_storage")).get("items") or [] if isinstance(i, dict)}
            have = hold().get(item, 0) or stored.get(item, 0)
            rows = content(raw("view_market", {"item_id": item}, "spacemolt_market")).get("items") or []
            bids = (rows[0].get("buy_orders") if rows and isinstance(rows[0], dict) else None) or []
            levels = [(o.get("price_each") or o.get("price") or 0, o.get("quantity") or 0) for o in bids if isinstance(o, dict)]
            units = int(min(have, sum(q for p, q in levels if p >= floor)))
            if units <= 0:
                if have:
                    say("%s: %d units, no bid at %d cr or more here (best %s): kept" % (item, have, floor, max([p for p, _q in levels] or [0])))
                break
            before = wallet()
            raw("sell", {"item_id": item, "quantity": units})
            time.sleep(11)
            got = wallet() - before
            say("sold %d %s: %+d cr" % (units, item, got))
            if got <= 0:
                notes.append("%s: a sale brought nothing" % item)
                break
            sold[item] = [sold.get(item, [0, 0])[0] + units, sold.get(item, [0, 0])[1] + got]
    ammo = ammo_ids()
    stashed = {}
    for item, units in hold().items():                   # the rest goes into storage here: the hold is free for the next work
        if units and item not in ammo:
            res = raw("deposit", {"item_id": item, "quantity": units, "target": target, "source": "cargo"}, "spacemolt_storage")
            if "error" in res and target == "faction":
                time.sleep(11)
                res = raw("deposit", {"item_id": item, "quantity": units, "target": "self", "source": "cargo"}, "spacemolt_storage")
            if "error" not in res:
                stashed[item] = units
            time.sleep(11)
    if stashed:
        say("stored at %s: %s" % (station[2], stashed))
    refresh_station_book_if_stale(raw, station, DATA, max_age_s=900.0)
    return sold


def update_scouting_poi(data_dir, sys_id, poi_id, poi_doc):
    """Merge live get_poi deposit readout into scouting/<sys>.json preserving original read_at and survey keys."""
    if not sys_id or not poi_id or not isinstance(poi_doc, dict):
        return False
    res_rows = poi_doc.get("resources") or (poi_doc.get("poi") or {}).get("resources")
    if not isinstance(res_rows, list):
        return False
    sdir = os.path.join(str(data_dir), "scouting")
    os.makedirs(sdir, exist_ok=True)
    path = os.path.join(sdir, "%s.json" % sys_id)
    lock_p = os.path.join(sdir, ".%s.lock" % sys_id)
    try:
        with open(lock_p, "a+", encoding="utf-8") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            try:
                doc = {}
                if os.path.isfile(path):
                    try:
                        with open(path, encoding="utf-8") as fh:
                            loaded = json.load(fh)
                        if isinstance(loaded, dict):
                            doc = loaded
                    except (OSError, ValueError):
                        doc = {}
                pois = doc.get("pois") if isinstance(doc.get("pois"), dict) else {}
                pois[str(poi_id)] = poi_doc
                doc["pois"] = pois
                if "system" not in doc:
                    doc["system"] = {"id": str(sys_id)}
                tmp = "%s.%d.tmp" % (path, os.getpid())
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(doc, fh, separators=(",", ":"))
                os.replace(tmp, path)
                return True
            finally:
                fcntl.flock(lf, fcntl.LOCK_UN)
    except OSError:
        return False


def refresh_station_book_if_stale(raw_fn, station, data_dir, max_age_s=900.0):
    """Zero-tick view_market refresh when a miner is already docked at `station` and local book is stale."""
    if not station or len(station) < 3:
        return 0
    sys_id, _poi_id, base_id = station[0], station[1], station[2]
    if not base_id:
        return 0
    mdir = os.path.join(str(data_dir), "market")
    mpath = os.path.join(mdir, "%s.json" % base_id)
    try:
        if os.path.isfile(mpath) and (time.time() - os.path.getmtime(mpath)) < float(max_age_s):
            return 0
        ans = content(raw_fn("view_market", {}, "spacemolt_market"))
        items = ans.get("items") if isinstance(ans, dict) else None
        if not isinstance(items, list) or not items:
            return 0
        rows = [
            {k: i.get(k) for k in ("item_id", "item_name", "category", "best_buy", "best_buy_qty", "buy_quantity", "best_sell", "best_sell_qty", "sell_quantity")}
            for i in items if isinstance(i, dict)
        ]
        os.makedirs(mdir, exist_ok=True)
        tmp = "%s.%d.tmp" % (mpath, os.getpid())
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({
                "base": base_id,
                "system": sys_id,
                "read_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "source": "view_market, miner docked",
                "items": rows,
            }, fh, separators=(",", ":"))
        os.replace(tmp, mpath)
        return len(rows)
    except Exception:
        return 0


def ammo_ids():
    """The item ids that are ammunition (data/catalog/ammo.json): they stay aboard."""
    try:
        with open(os.path.join(DATA, "catalog", "ammo.json"), encoding="utf-8") as handle:
            return set(json.load(handle))
    except (OSError, ValueError):
        return set()


def store_last_load(call, say, quoted, station, notes, target="self"):
    """A run without a sale ends with its last load in storage: dock at the route's station and store the hold when more
    than five units of goods are aboard (the dispatcher's line for requires.empty_hold), so that the next route that wants
    an empty hold opens to the ship. Returns the units found aboard."""
    rows = call("GET", "/accounts/%s/state/cargo" % quoted)[1]
    ammo = ammo_ids()
    aboard = sum(int(r.get("quantity") or 0) for r in (rows if isinstance(rows, list) else [])
                 if isinstance(r, dict) and r.get("item_id") not in ammo)
    if aboard > 5:
        say("%d units aboard at the end of the run: stored at %s" % (aboard, station[2]))
        sell_at_station(call, say, quoted, station, [], notes, target)
    return aboard


def gift_of(text):
    """A mine route's `gift` as dispatch.command passes it (JSON), or None; a bare word is the receiver alone."""
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return str(text)


def strict_classes():
    """True while the switch data/fleet/strict-classes-on stands (handover.on): a route's `gift` replaces its sale."""
    import handover                                      # here, not at the top: main() puts the fleet folder on the path
    return handover.on(DATA)


def give_at_station(call, say, quoted, pilot, station, gift, notes, route_id=None, data=None):
    """The hand-over at the end of a run (r22): dock at the route's station and store the hold (sell_at_station with
    no sale), then give the goods the gift names from the storage there to the receiver (handover.give, read back
    from the storage). Returns handover.give's answer, or None when the dock did not hold."""
    import handover                                      # here, not at the top: only a run that gives loads it
    docked = len(notes)
    sell_at_station(call, say, quoted, station, [], notes)
    if any(note.startswith("not docked for the sale") for note in notes[docked:]):
        return None
    raw = lambda action, params, group="spacemolt": call("POST", "/accounts/%s/raw" % quoted, {"toolGroup": group, "action": action, "params": params})[1]
    cargo = lambda: {r.get("item_id"): int(r.get("quantity") or 0) for r in (lambda rows: rows if isinstance(rows, list) else [])(
        call("GET", "/accounts/%s/state/cargo" % quoted)[1]) if isinstance(r, dict)}
    spec = handover.spec_of(gift)
    handed = handover.give(raw, cargo, say, time.sleep, pilot, station[2], dict(spec, source=spec.get("source") or "both"), data or DATA, route_id)
    if handed["note"]:
        notes.append(handed["note"])
    return handed


def option(args, name, default):
    return args[args.index(name) + 1] if name in args else default


_PROTECTED_ITEMS = frozenset({"fuel", "fuel_cell", "antimatter_containment_cell"})
_PROTECTED_TOKENS = ("ammo", "probe", "repair_kit", "beacon", "laser", "harvester", "scanner", "booster", "expander", "shield", "armor", "torpedo", "missile", "rounds", "outpost_kit", "station_core")
_RAW_SUFFIXES = ("_ore", "_ice", "_gas", "_crystal", "_dust", "_shale", "_sand", "_residue", "_fragments")


def load_raw_mineables(data_dir):
    """Return the set of catalog mineable raw ore/ice/gas item IDs from the latest catalog snapshot."""
    import glob as _glob
    cat_dir = os.path.join(str(data_dir), "catalog")
    files = sorted(f for f in _glob.glob(os.path.join(cat_dir, "*.json")) if os.path.basename(f)[0].isdigit())
    raw = set()
    if files:
        try:
            with open(files[-1], encoding="utf-8") as fh:
                cat = json.load(fh)
            items = cat.get("items") or {}
            vals = items.values() if isinstance(items, dict) else items
            for x in vals:
                if isinstance(x, dict) and str(x.get("category") or "").lower() in ("ore", "raw", "mineral"):
                    iid = str(x.get("id") or "").strip()
                    if iid and iid not in _PROTECTED_ITEMS:
                        raw.add(iid)
        except (OSError, ValueError):
            pass
    return raw


def _is_protected(item_id):
    cid = str(item_id or "").strip().lower()
    if not cid or cid in _PROTECTED_ITEMS or cid.startswith("fuel_"):
        return True
    return any(tok in cid for tok in _PROTECTED_TOKENS)


def check_floor_breached(resources, min_left_pct=0.0, floor_resource="", min_left_units=0):
    """Return (resource_id, remaining, max_remaining, floor_units) when a belt hits its floor, else None."""
    pct = float(min_left_pct or 0.0)
    min_u = int(min_left_units or 0)
    if pct <= 0.0 and min_u <= 0:
        return None
    target = str(floor_resource or "").strip()
    rows = [r for r in (resources or ()) if isinstance(r, dict)]
    if not rows:
        return None
    if target:
        cand = [r for r in rows if str(r.get("resource_id") or r.get("item_id") or "") == target]
    else:
        cand = [max(rows, key=lambda r: int(r.get("max_remaining") or r.get("remaining") or 0))]
    for r in cand:
        rid = str(r.get("resource_id") or r.get("item_id") or "")
        rem = int(r.get("remaining") or 0)
        mx = int(r.get("max_remaining") or 0)
        fl = max(min_u, int(round(mx * pct / 100.0)) if (pct > 0.0 and mx > 0) else 0)
        if fl > 0 and rem <= fl:
            return (rid, rem, mx, fl)
    return None


def pick_jettison(cargo_rows, gangue=(), keep_items=(), used_ratio=0.0, raw_ids=None):
    """Choose [(item_id, qty), ...] to jettison while undocked on a belt.
    Supports both blocklist mode (`gangue`: drop named unwanted byproducts) and whitelist mode
    (`keep_items`: keep only target resources, drop every other raw mined ore/ice/gas).
    Never jettisons fuel, ammo, modules, kits, or antimatter containment cells.
    Drops once qty >= 5 (or >= 1 when cargo hold is >= 80% full) so multi-byproduct belts never clog small holds."""
    gset = {str(x).strip() for x in (gangue or ()) if str(x).strip()}
    kset = {str(x).strip() for x in (keep_items or ()) if str(x).strip()}
    if not gset and not kset:
        return []
    rset = set(raw_ids) if raw_ids else set()
    min_qty = 1 if float(used_ratio or 0.0) >= 0.80 else 5
    drops = []
    for row in cargo_rows or ():
        if not isinstance(row, dict):
            continue
        cid = str(row.get("item_id") or "").strip()
        qty = int(row.get("quantity") or 0)
        if not cid or qty < min_qty or _is_protected(cid):
            continue
        if kset:
            is_raw = (cid in rset) or cid.endswith(_RAW_SUFFIXES)
            if is_raw and cid not in kset:
                drops.append((cid, qty))
        elif cid in gset:
            drops.append((cid, qty))
    return drops


def main():
    args = sys.argv[1:]
    pilot, belt, station = args[0], args[1].split(":"), args[2].split(":")
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import division                               # the division's lock: own ships only, never a pilot another program flies
    division.require(pilot)
    minutes = float(option(args, "--minutes", "45"))
    route_id = option(args, "--route", "mine-" + belt[1])
    deposit = "faction" if option(args, "--deposit", "personal") == "faction" else "personal"
    target = "faction" if deposit == "faction" else "self"     # the storage call's word for the same choice
    quoted = urllib.parse.quote(pilot, safe="")
    order_file = os.path.join(DATA, "fleet", "orders", pilot + ".json")

    def call(method, path, body=None, timeout=120):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(GATE + path, data=data, method=method, headers={"Content-Type": "application/json"} if data else {})
        try:
            with (LISTENER if path.endswith("/goal") else OPENER).open(request, timeout=timeout) as answer:     # a goal listens for the stop
                return answer.status, json.loads(answer.read().decode("utf-8", "replace") or "{}")
        except urllib.error.HTTPError as error:
            try:
                return error.code, json.loads(error.read().decode("utf-8", "replace") or "{}")
            except ValueError:
                return error.code, {}
        except Exception as error:
            return 0, {"error": "%s: %s" % (type(error).__name__, error)}

    def say(text):
        print(time.strftime("%H:%M:%S", time.gmtime()), pilot, text, flush=True)
        try:
            os.utime(order_file)
        except OSError:
            pass

    def numbers():
        """(credits, ore mined so far); None for a value that could not be read."""
        try:
            live = (re.sub(r"[^A-Za-z0-9_.-]", "_", pilot)[:60] or "pilot") + ".json"      # the collector's file-name rule
            with open(os.path.join(DATA, "fleet", "ships", live), encoding="utf-8") as handle:
                ship = json.load(handle)
        except (OSError, ValueError):
            ship = {}
        return credits_of(call("GET", "/accounts/" + quoted)[1]), ore_of(ship)

    manage_order = "--no-order" not in args
    if manage_order:
        os.makedirs(os.path.dirname(order_file), exist_ok=True)
        with open(order_file, "w", encoding="utf-8") as handle:
            json.dump({"pilot": pilot, "what": "mine " + route_id, "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, handle)
        atexit.register(lambda: os.path.exists(order_file) and os.remove(order_file))
    started = time.time()
    credits_before, ore_before = numbers()
    loop = {"type": "mining", "options": {"miningSystemId": belt[0], "beltPoiId": belt[1], "sellSystemId": station[0], "sellStationPoiId": station[1],
                                          "sellBaseId": station[2], "skipMarket": "--sell" not in args, "depositTarget": deposit, "retryOnDepleted": True}}
    status, answer, notes, stopped = 0, {}, [], ""
    try:
        for _ in range(40):                              # a goal of an earlier runner may still be running
            status, answer = call("POST", "/accounts/%s/loop" % quoted, loop)
            if status in (200, 201) and "error" not in answer:
                break
            time.sleep(15)
        say("mining loop at %s, ore to %s: %s %s" % (belt[1], station[2], status, str(answer.get("error") or "started")[:100]))
        notes = [] if status in (200, 201) and "error" not in answer else ["loop not started"]
        gangue = [g.strip() for g in option(args, "--jettison-gangue", "").split(",") if g.strip()]
        keep_items = [k.strip() for k in option(args, "--keep-items", "").split(",") if k.strip()]
        min_left_pct = float(option(args, "--min-left-pct", "0") or 0)
        min_left_units = int(option(args, "--min-left-units", "0") or 0)
        floor_resource = option(args, "--floor-resource", "").strip()
        raw_mineables = load_raw_mineables(DATA) if keep_items else None
        jettisoned = {}
        poll_idx = 0
        while not notes and time.time() - started < minutes * 60 and not os.path.exists(os.path.join(DATA, "fleet", "STOP")):
            time.sleep(30)
            poll_idx += 1
            try:
                if os.path.exists(order_file):
                    os.utime(order_file)
            except OSError:
                pass
            loop_state = call("GET", "/accounts/%s/loop" % quoted)[1]
            if (min_left_pct > 0 or min_left_units > 0) and loop_state.get("running") and poll_idx % 3 == 0:
                try:
                    st_acc = (call("GET", "/accounts/" + quoted)[1].get("state") or {})
                    loc = st_acc.get("location") or {}
                    cur_poi = str(loc.get("poi_id") or loc.get("poi") or "")
                    if not st_acc.get("docked_at_base") and (not cur_poi or cur_poi == belt[1]):
                        st_p, ans_p = call("POST", "/accounts/%s/raw" % quoted, {"toolGroup": "spacemolt", "action": "get_poi", "params": {}})
                        if st_p in (200, 201) and isinstance(ans_p, dict) and "error" not in ans_p:
                            sc_p = content(ans_p)
                            update_scouting_poi(DATA, belt[0], belt[1], sc_p)
                            res_rows = sc_p.get("resources") or (sc_p.get("poi") or {}).get("resources") or []
                            hit = check_floor_breached(res_rows, min_left_pct=min_left_pct, floor_resource=floor_resource, min_left_units=min_left_units)
                            if hit:
                                rid_h, rem_h, mx_h, fl_h = hit
                                msg_h = "field floor reached: %s %d/%d (floor %d)" % (rid_h, rem_h, mx_h, fl_h)
                                say(msg_h + "; stopping early to preserve regrowth")
                                notes.append(msg_h)
                                break
                except Exception:
                    pass
            if (gangue or keep_items) and loop_state.get("running"):
                try:
                    st_acc = (call("GET", "/accounts/" + quoted)[1].get("state") or {})
                    if not st_acc.get("docked_at_base"):
                        sh = st_acc.get("ship") or {}
                        cap = float(sh.get("cargo_capacity") or sh.get("cargo_max") or 0)
                        used = float(sh.get("cargo_used") or sum(int(r.get("quantity") or 0) for r in (sh.get("cargo") or []) if isinstance(r, dict)))
                        ratio = (used / cap) if cap > 0 else 0.0
                        for cid, cqty in pick_jettison(sh.get("cargo") or [], gangue=gangue, keep_items=keep_items, used_ratio=ratio, raw_ids=raw_mineables):
                            st_j, ans_j = call("POST", "/accounts/%s/raw" % quoted, {"toolGroup": "spacemolt", "action": "jettison", "params": {"item_id": cid, "quantity": cqty}})
                            if st_j in (200, 201) and "error" not in ans_j:
                                jettisoned[cid] = jettisoned.get(cid, 0) + cqty
                except Exception:
                    pass
            if not loop_state.get("running"):
                notes.append("the loop ended by itself: " + str(loop_state.get("lastFailure") or "")[:80])
    except SystemExit as leave:                          # told to stop (runhost.py's stop file or its end, a signal): the run still ends whole
        stopped = leave.code if isinstance(leave.code, str) and leave.code else "stopped"
        notes.append(stopped)
        say("told to stop (%s): the loop is ended and the row written; nothing is sold or stored" % stopped)
    if jettisoned:
        say("jettisoned gangue: " + ", ".join("%s x%d" % (k, v) for k, v in sorted(jettisoned.items())))
    call("DELETE", "/accounts/%s/loop" % quoted)
    for _ in range(0 if stopped else 40):                # let the step in flight end; a stopped run leaves at once
        account = call("GET", "/accounts/" + quoted)[1]
        if not account.get("hasExecutingGoal"):
            break
        time.sleep(15)
    sold = {}
    wanted = [(pair.split(":")[0], int(pair.split(":")[1])) for pair in option(args, "--sell-items", "").split(",") if pair.count(":") == 1]
    gift, handed = gift_of(option(args, "--gift", "")), None       # r22: a mine route's `gift`, the hand-over instead of the sale
    try:
        if stopped:
            pass                                         # whoever stopped the run wants the ship now
        elif gift and target == "self" and "loop not started" not in notes and not os.path.exists(os.path.join(DATA, "fleet", "STOP")) \
                and strict_classes():                    # r22: with data/fleet/strict-classes-on the goods go to a pilot of ours, nothing is sold
            handed = give_at_station(call, say, quoted, pilot, station, gift, notes, route_id)
            print(handed["line"] if handed else "RESULT gift %s at %s: not docked, nothing given" % (pilot, station[2]), flush=True)
        elif wanted and "loop not started" not in notes and not os.path.exists(os.path.join(DATA, "fleet", "STOP")):
            sold = sell_at_station(call, say, quoted, station, wanted, notes, target)
        elif "loop not started" not in notes and not os.path.exists(os.path.join(DATA, "fleet", "STOP")):
            store_last_load(call, say, quoted, station, notes, target)  # a partial load left aboard closes every empty_hold route
    except SystemExit as leave:                          # told to stop on the way to the station (its dock goal listens): the row is still written
        stopped = leave.code if isinstance(leave.code, str) and leave.code else "stopped"
        notes.append(stopped)
        say("told to stop (%s) on the way to the station: the row is written; the engine's goal goes on" % stopped)
    credits_after, ore_after = numbers()
    took = (time.time() - started) / 60
    if credits_before is None or credits_after is None:
        notes.append("wallet not read")
    delta = 0 if "wallet not read" in notes else credits_after - credits_before
    ore = None if ore_before is None or ore_after is None else ore_after - ore_before
    row = {"route": route_id, "kind": "mine", "pilot": pilot, "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)), "minutes": round(took, 1),
           "credits_before": credits_before, "credits_after": credits_after, "delta": delta, "one_time": 0,
           "ore": ore, "resource": floor_resource or "", "deposit": deposit, "station": station[2], "belt": belt[0] + ":" + belt[1],
           "sold": sold, "notes": notes}
    if handed:                                           # r22: what the hand-over gave, and to whom (no wallet moves: no earning)
        row.update(given=handed["given"], given_to=handed["to"])
    elif deposit == "faction" and ore and ore > 0 and floor_resource and not sold and "loop not started" not in notes:
        try:
            import handover as _ho_m
            _ho_m.record(DATA, {"at": int(time.time()), "base": station[2], "from": pilot, "to": "Faction", "items": {floor_resource: int(ore)}, "route": route_id})
        except Exception:
            pass
    os.makedirs(os.path.join(DATA, "routes"), exist_ok=True)
    with open(os.path.join(DATA, "routes", "runs.jsonl"), "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.write(json.dumps(row, separators=(",", ":")) + "\n")
    print("RESULT %s: mined %s ore at %s in %.0f min | sold (units, credits) %s | credits %s -> %s (%+d) | %s" % (
        pilot, "an unread amount of" if ore is None else ore, belt[1], took, sold or "nothing", credits_before, credits_after, delta,
        "; ".join(notes) or "no notes"), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
