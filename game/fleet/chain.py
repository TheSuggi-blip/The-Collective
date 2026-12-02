#!/usr/bin/env python3
"""chain.py -- the value chain in one table: the eight stages of the business plan in order, each with whether it is fed, working and having its output taken away, and the stage that limits the plant.

WHAT: the fleet is one production chain: Sense (scouts read systems, books, fields, herds) -> Extract (miners and
      hunters land ore, gas, ice and loot in storage) -> Move (haulers and tenders carry stock from lockboxes to desks,
      workshops and our bases, fuel into base bunkers, rescue dry ships) -> Upgrade (crafter desks and field workshops
      refine and build) -> Sell (traders and Bursar desks turn goods into outside cash) -> Serve (our bases and the
      liners earn tourism, refuel, tax and rent) -> Protect (fleet and defense guard bases and lanes) -> Reinvest (the
      treasury against its floors, hull and module upgrades queued and served). One line a stage (plus two detail
      lines): its ships at work against all and the idle share, its INPUT (is it fed), its OUTPUT over 1, 6 and 24 hours
      where the store measures it, and a STATE word; under the table the stages that are not OK and, last, the
      RATE-LIMITING STAGE. The figures come from what the fleet already computes:
        wing_kpis (kpi_engine's wing scorecards)   ships, ships with work, idle; scans, value landed, loot, crafted
                                                   value, liner revenue, live against built Appeal, per window
        data/fleet/kpi_snapshot.json (kpi_engine)  outside cash revenue (accounting's realized revenue: wallet income,
                                                   passive inflows, station payouts) per window; reading freshness
        kpi_engine._load_fair_unit_prices          the price every stock figure is valued at
        kpi_engine._compute_bunker_and_supply_sla  outpost bunker fuel against its target
        supply_status (supply.py)                  the supply chains short of their keep
        stock_hour (store.py)                      the faction storage's change over 24 hours
        station_telemetry, station_revenue_log     base tanks, venues stocked, tourism and refuel payouts
        stats_pilot_hour (stats.py)                hulls lost; faction, stats_money_hour: the treasury and its change
        wallet.py FUND_FLOOR, TOPUP_FLOOR          the treasury's floors (read from the file, not imported)
        data/fleet/upgrade_queue.json (upgrades.py) upgrades waiting and served
      Computed here because nothing else gives it: which movers did real work (a ship whose newest finished run moved
      goods, from the notes in runs.row; kpi_engine counts runs, not ships, and counts a run without notes as work),
      the units they moved, and where stock waits (lockboxes and storage at stations no desk ship is docked at,
      against stock within reach of a docked desk).
RULES:
  - STATE, decided in this order on measured figures only (THRESHOLDS below, one dict, each with its reason):
      not measured  no figure of the stage is held by the store (never a guess, never a zero for unknown)
      DOWN          the stage has ships and none of them started a run, by the finished runs, within down_minutes
      STARVED       its input is empty: scouts or guards dry, no ore left, nothing waiting to move, no raw stock at
                    the crafter desks, nothing at the desks nor listed, a base fuel store empty or venues unstocked,
                    the treasury under the floor that funds upgrades
      BLOCKED       its output piles up because the next stage does not take it: stock waits outside the desks and
                    the movers are not moving it (Extract); goods are listed but outside cash stays under
                    cash_conversion_min of the value produced (Sell)
      IDLE          more than idle_share_max of its ships without work; for Move a ship is at work only when its
                    newest finished run ended within move_recent_minutes and moved goods (a docked watch is not work)
      OK            none of the above
  - RATE-LIMITING STAGE: the stage the most stages name. Every stage whose state is DOWN, STARVED, BLOCKED or IDLE
    names one stage: a STARVED stage the stage that should feed it (FEEDER), a BLOCKED stage the stage that should
    take its output (TAKER; Sell's taker is the outside market, so Sell names itself), a DOWN or IDLE stage itself.
    The stage named most often limits the plant; among equals the first in chain order. A stage `not measured`
    never decides it. (The first-not-OK rule named Sense on 2026-12-02 for 18 % idle scouts, while 71 % of the
    movers moved nothing and Extract and Serve both pointed at Move: stock piling up in front of a stage and hunger
    behind it are the sign of the slow step, an idle share alone is not.)
  - Cash conversion = outside cash revenue / value produced (value Extract landed + value Upgrade added, same
    window). Value in storage is not income.
  - It reads only: the store's read copy (worldcache.ro_db) and four files of the data folder; it writes nothing and
    sends no game command.
WHY:  Suggi and the Fleet Admiral, 2026-12-02: on 2026-11-30 the 90 haulers stood 29 hours behind a stale route
      condition; upstream stages kept producing into storage and looked excellent, downstream stages starved, and no
      profit figure showed the cause. The plan's governing rule: the plant's output is the output of its slowest
      stage; every review walks the chain in order and asks of each stage whether it is fed, working, and its output
      taken away; the idle rate per stage and the cash conversion are read first.

USAGE:
  chain.py                 the value chain, one line a stage, the rate-limiting stage last
  chain.py --json          the same as JSON (every figure with its window and source)
  --root <dir>   the repository's game/ folder (default: the parent of this file's folder)
  --data <dir>   the unit's data folder (default /srv/collective/data)

Stdlib only. ASCII only.
"""

import ast
import calendar
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import kpi_engine                                  # noqa: E402  wing ids, fair prices, bunker fill
import worldcache                                  # noqa: E402  the read-only connection

DATA_DEFAULT = "/srv/collective/data"
WINDOWS = (1, 6, 24)                                # hours of every rate

THRESHOLDS = {
    # IDLE: the fleet's own control band for idle ships (stats alerts) sits near 5 % with its upper edge near 11 %;
    # above 15 % a stage leaves ships unused beyond normal churn (births, refits, hand-overs).
    "idle_share_max": 0.15,
    # Move at work: a haul or tender run lasts some 20 minutes; a mover whose newest finished run that moved goods
    # ended longer ago than two hours is waiting, whatever route it is assigned to (the 2026-11-30 case).
    "move_recent_minutes": 120,
    # DOWN: the store sees a run only when it ends; with tens of ships a working stage ends runs every few minutes,
    # so an hour without a single started run means the stage has stopped.
    "down_minutes": 60,
    # dry: below a tenth of its tank a ship cannot make a round trip; the rescue tenders count the same ships.
    "dry_fuel_pct": 10.0,
    # STARVED (Sense, Protect): when more than a quarter of a stage's ships are dry its work is cut by fuel, not orders.
    "dry_share_max": 0.25,
    # Move fed / Extract BLOCKED: stock worth more than this waiting outside the desks is a backlog worth a trip;
    # below it a docked watch is the right answer.
    "backlog_value_min": 50000,
    # STARVED (Serve): a base fuel store (a station tank, an outpost bunker against its target) under a tenth cannot
    # serve refuel or keep the base supplied.
    "tank_empty_pct": 10.0,
    # STARVED (Serve): under half of the built venues stocked, most of the Appeal we built earns nothing.
    "venues_stocked_min_pct": 50.0,
    # BLOCKED (Sell): outside cash under a tenth of the value produced over 6 hours while goods stand listed means
    # the market is not taking them; between a tenth and one the figure is shown for the reader to judge.
    "cash_conversion_min": 0.10,
    # BLOCKED (Sell) needs at least this much listed, so a handful of stray orders never blocks the stage.
    "listed_value_min": 10000,
}

STAGES = (            # (number, name, wings of wing_kpis / the manifest; the 8A row is our bases and has no ships)
    (1, "Sense", ("7A", "7B")),
    (2, "Extract", ("3A", "3B", "3C", "3D", "3E", "2A-2B")),
    (3, "Move", ("6A", "6C")),
    (4, "Upgrade", ("5A", "5B")),
    (5, "Sell", ("4A", "4B", "4C")),
    (6, "Serve", ("8A", "6B")),
    (7, "Protect", ("1A-1C",)),
    (8, "Reinvest", ()),
)
NAMES = {n: name for n, name, _w in STAGES}
FEEDER = {1: 3, 2: 1, 3: 2, 4: 3, 5: 4, 6: 3, 7: 3, 8: 5}   # who should feed a STARVED stage (fuel comes by Move)
TAKER = {2: 3, 3: 4, 4: 5, 5: 5}                            # who should take a BLOCKED stage's output
DESK_WINGS = ("4C", "5A")                                   # Bursar desks and refiner desks: stock within their reach
CRAFT_DESK_WINGS = ("5A",)
RAW_CATEGORIES = ("ore",)                                   # the catalog's category of what is mined
WAITING = ("queued", "funding", "funded", "building")       # an upgrade not yet served (kpi_engine's own states)
NOT_OK = ("DOWN", "STARVED", "BLOCKED", "IDLE")

WORK_NOTE = re.compile(r"^(?:supply \d|liquidated \d|liq->bursar \d|hub_upkeep (?:bunker \+)?\d|cons->\w+ \d|"
                       r"backhaul \d|backhaul_mission |arb (?:sold|stored|listed) \d|arb->bursar \d|"
                       r"fuel_rescue (?:gifted|pumped)|freight [0-9a-f]+ \+|bunker \+\d)")
UNITS_NOTE = re.compile(r"^(?:supply|liquidated|liq->bursar|hub_upkeep(?: bunker)?|cons->\w+|backhaul|"
                        r"backhaul_mission fallback sold/gifted|arb sold|arb stored|arb listed|arb->bursar|"
                        r"fuel_rescue gifted|bunker) \+?(\d+)")
NUMBER = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")

SQL_WINGS = "SELECT win, wing_id, ships, working, idle, kpis_json, t FROM wing_kpis"
SQL_SHIPS = "SELECT pilot, fuel, max_fuel, docked, base, t FROM ships"
SQL_RUNS_SINCE = "SELECT pilot, started, t FROM runs WHERE t >= ?"
SQL_FACTION_STORAGE = "SELECT base, item, units FROM faction_storage WHERE units > 0"
SQL_HOLDINGS = ("SELECT place, item, SUM(units) FROM holdings WHERE member != 'Faction' AND place != 'hold' "
                "AND units > 0 GROUP BY place, item")
SQL_BASES = "SELECT base, name, kind FROM bases"
SQL_ITEMS = "SELECT id, category FROM items"
SQL_SELL_ORDERS = "SELECT COUNT(*), SUM(value_cr) FROM cltv_sell_orders"
SQL_SUPPLY = "SELECT status, COUNT(*) FROM supply_status GROUP BY status"
SQL_FACTION_HOURS = "SELECT hour, item, units FROM stock_hour WHERE division = 'Faction' AND hour >= ?"
SQL_TELEMETRY = ("SELECT base, name, kind, fuel, max_fuel, condition, hull, max_hull, satisfied_count, "
                 "total_service_infra FROM station_telemetry WHERE is_own = 1")
SQL_REVENUE = "SELECT event_type, SUM(amount) FROM station_revenue_log WHERE t >= ? GROUP BY event_type"
SQL_LOSSES = "SELECT SUM(gain) FROM stats_pilot_hour WHERE key = 'ships_lost' AND gain > 0 AND hour >= ?"
SQL_TREASURY = "SELECT treasury, t FROM faction"
SQL_TREASURY_HOURS = ("SELECT hour, treasury FROM stats_money_hour WHERE division = 'Fleet' AND treasury IS NOT NULL "
                      "AND hour >= ? ORDER BY hour")
SQL_FIELDS = "SELECT COUNT(*), SUM(CASE WHEN remaining > 0 THEN 1 ELSE 0 END) FROM fields"
SQL_HERDS = "SELECT COUNT(*), SUM(count) FROM herds WHERE count > 0"


# ----------------------------------------------------------------------------------------------------- reading

def _objects(conn):
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
    except sqlite3.Error:
        return set()


def _rows(conn, have, needs, sql, params=()):
    """The rows of one query, or None when a table it reads is missing (not measured)."""
    if any(n not in have for n in needs):
        return None
    try:
        return conn.execute(sql, params).fetchall()
    except sqlite3.Error:
        return None


def _json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _num(value):
    try:
        return None if value is None or isinstance(value, bool) else float(value)
    except (TypeError, ValueError):
        return None


def _add(*values):
    """The sum of the measured values; None when none is measured."""
    got = [v for v in values if v is not None]
    return sum(got) if got else None


def _iso(text):
    try:
        return calendar.timegm(time.strptime(str(text)[:19], "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return None


def kpi_numbers(kpis_json, key):
    """The numbers of one wing KPI's value (kpi_engine writes them as text, e.g. '+200,867 cr/h' or '7 / 47'),
    with the unit word that follows; None when the wing does not carry the KPI."""
    try:
        entries = json.loads(kpis_json or "[]")
    except ValueError:
        return None
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and entry.get("k") == key:
            text = str(entry.get("v") or "")
            return [float(m.replace(",", "")) for m in NUMBER.findall(text)], text
    return None


def floors(wallet_path=None):
    """{FUND_FLOOR, TOPUP_FLOOR} as wallet.py sets them, read from its source (no import, no side effect)."""
    out = {}
    try:
        tree = ast.parse(Path(wallet_path or HERE / "wallet.py").read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return out
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in ("FUND_FLOOR", "TOPUP_FLOOR") and isinstance(node.value, ast.Constant):
                out[node.targets[0].id] = node.value.value
    return out


def manifest_wings(repo_root):
    """{pilot: wing id} from the fleet manifest, mapped the way kpi_engine maps it."""
    import manifest_wings as mw
    by_pilot, _rows_m = mw._load(str(repo_root))
    return {p: kpi_engine.wing_id_of(v.get("wing"), v.get("division")) for p, v in by_pilot.items()}


def is_work(notes):
    """True when a run's notes say it moved goods (haul.py writes one note per job done; a docked watch is none)."""
    return any(WORK_NOTE.match(str(n).strip()) for n in (notes or []))


def units_moved(notes):
    total = 0
    for n in notes or []:
        m = UNITS_NOTE.match(str(n).strip())
        if m:
            total += int(m.group(1))
    return total


# ----------------------------------------------------------------------------------------------------- building

def build(conn, data_dir, now=None, pilot_wing=None, repo_root=None, wallet_path=None):
    """The value chain from an open read-only connection and the data folder: {now, stages, limit, not_ok, ages}."""
    now = float(now if now is not None else time.time())
    data = Path(data_dir)
    have = _objects(conn)
    th = THRESHOLDS
    if pilot_wing is None:
        try:
            pilot_wing = manifest_wings(repo_root or HERE.parent.parent)
        except (OSError, ImportError):
            pilot_wing = {}
    ages = {}

    # wing scorecards, per window
    wings = {}
    for win, wid, ships, working, idle, kpis, t in _rows(conn, have, ("wing_kpis",), SQL_WINGS) or []:
        wings.setdefault(str(win), {})[str(wid)] = {"ships": ships, "working": working, "idle": idle, "kpis": kpis}
        ages["wing_kpis"] = now - float(t or now)
    counts = wings.get("6h") or wings.get("1h") or wings.get("24h") or {}

    def wing_sum(win, ids, key, unit=None):
        """The sum of one KPI over wings for a window; None when no wing of them carries it."""
        found, total = False, 0.0
        for wid in ids:
            got = kpi_numbers(((wings.get(win) or {}).get(wid) or {}).get("kpis"), key)
            if got is None:
                continue
            nums, text = got
            if unit and unit not in text:          # kpi_engine prints XP/h when nothing was crafted: 0 credits
                found = True
                continue
            if nums:
                found, total = True, total + nums[0]
        return total if found else None

    snap = _json(data / "fleet" / "kpi_snapshot.json", {})
    snap_w = snap.get("windows") if isinstance(snap, dict) else {}
    if isinstance(snap, dict) and snap.get("updated_at"):
        ages["kpi_snapshot"] = now - float(snap["updated_at"])

    def snap_fleet(hours, key):
        fl = ((snap_w or {}).get("%dh" % hours) or {}).get("fleet") or {}
        return _num(fl.get(key))

    # ships, by stage
    ships = {}
    for pilot, fuel, max_fuel, docked, base, t in _rows(conn, have, ("ships",), SQL_SHIPS) or []:
        ships[str(pilot)] = {"fuel": _num(fuel), "max_fuel": _num(max_fuel), "docked": docked, "base": base,
                             "wing": pilot_wing.get(str(pilot))}
        if t:
            ages["ships"] = min(ages.get("ships", now), max(0.0, now - float(t)))

    def pilots_of(ids):
        return [p for p, s in ships.items() if s["wing"] in ids]

    def dry(ids):
        ps = [ships[p] for p in pilots_of(ids) if ships[p]["max_fuel"]]
        if not ps:
            return None
        n = sum(1 for s in ps if (s["fuel"] or 0) < th["dry_fuel_pct"] / 100.0 * s["max_fuel"])
        return n, len(ps)

    # runs of the last 24 hours: the newest start per pilot; the movers' runs whole
    newest_start = {}
    runs = _rows(conn, have, ("runs",), SQL_RUNS_SINCE, (int(now - 24 * 3600),))
    for pilot, started, _t in runs or []:
        if started and str(started) > newest_start.get(pilot, ""):    # ISO times sort as text: parse the newest only
            newest_start[pilot] = str(started)
    movers = pilots_of(STAGES[2][2])
    move_runs = []
    if runs is not None and movers:
        marks = ",".join("?" * len(movers))
        try:
            move_runs = conn.execute("SELECT pilot, t, row FROM runs WHERE t >= ? AND pilot IN (" + marks + ")",
                                     [int(now - 24 * 3600)] + movers).fetchall()
        except sqlite3.Error:
            move_runs = None

    # prices and stock places
    try:
        prices = kpi_engine._load_fair_unit_prices(conn, str(data))
    except sqlite3.Error:
        prices = {}
    category = {i: c for i, c in (_rows(conn, have, ("items",), SQL_ITEMS) or [])}
    our_bases = {str(b): (n, k) for b, n, k in (_rows(conn, have, ("bases",), SQL_BASES) or [])}
    desk_bases = {s["base"] for s in ships.values() if s["wing"] in DESK_WINGS and s["docked"] and s["base"]}
    craft_bases = {s["base"] for s in ships.values() if s["wing"] in CRAFT_DESK_WINGS and s["docked"] and s["base"]}
    fstore = _rows(conn, have, ("faction_storage",), SQL_FACTION_STORAGE)
    hold = _rows(conn, have, ("holdings",), SQL_HOLDINGS)
    stock = None
    if fstore is not None or hold is not None:
        stock = {"wait_u": 0, "wait_v": 0.0, "desk_u": 0, "desk_v": 0.0, "raw_u": 0, "raw_v": 0.0}
        for place, item, units in list(fstore or []) + list(hold or []):
            place, item, units = str(place), str(item), int(units or 0)
            if item == "fuel" or place in our_bases:          # a bunker, or stock already delivered to our base
                continue
            value = units * float(prices.get(item, 0.0))
            if place in desk_bases:
                stock["desk_u"] += units
                stock["desk_v"] += value
                if place in craft_bases and category.get(item) in RAW_CATEGORIES:
                    stock["raw_u"] += units
                    stock["raw_v"] += value
            else:
                stock["wait_u"] += units
                stock["wait_v"] += value

    # faction storage change over 24 hours (stock_hour, division Faction)
    growth = None
    fh = _rows(conn, have, ("stock_hour",), SQL_FACTION_HOURS, (int(now - 26 * 3600),))
    if fh:
        by_hour = {}
        for hour, item, units in fh:
            by_hour.setdefault(int(hour), {})[str(item)] = int(units or 0)
        hours = sorted(by_hour)
        old = [h for h in hours if h <= hours[-1] - 24 * 3600]
        if old:
            a, b = by_hour[old[-1]], by_hour[hours[-1]]
            items = set(a) | set(b)
            growth = (sum(b.get(i, 0) - a.get(i, 0) for i in items),
                      sum((b.get(i, 0) - a.get(i, 0)) * float(prices.get(i, 0.0)) for i in items))

    supply = _rows(conn, have, ("supply_status",), SQL_SUPPLY)
    supply = {str(s): int(n) for s, n in supply} if supply is not None else None

    stages = []

    def stage(n, ids):
        """Ships, ships with work and the idle share from wing_kpis; the newest run start of the stage's ships."""
        st = {"n": n, "name": NAMES[n], "wings": list(ids), "fed": [], "out": [], "src": set(), "figures": {}}
        rows = [counts[w] for w in ids if w in counts]
        if rows:
            st["ships"] = sum(int(r["ships"] or 0) for r in rows)
            st["working"] = sum(int(r["working"] or 0) for r in rows)
            st["idle"] = sum(int(r["idle"] or 0) for r in rows)
            st["idle_share"] = (st["idle"] / float(st["ships"])) if st["ships"] else None
            st["src"].add("w")
        else:
            st["ships"] = st["working"] = st["idle"] = st["idle_share"] = None
        ps = pilots_of(ids)
        starts = [newest_start[p] for p in ps if p in newest_start]
        newest = _iso(max(starts)) if starts else None
        st["last_start_min"] = ((now - newest) / 60.0) if newest is not None else (None if runs is None or not ps else 24 * 60.0)
        st["input_empty"] = st["piling"] = None
        return st

    def rates(fn):
        return {h: fn(h) for h in WINDOWS}

    # 1 Sense
    s = stage(1, STAGES[0][2])
    d = dry(STAGES[0][2])
    s["figures"]["dry"] = d
    if d:
        s["fed"].append("scouts below %d%% fuel: %d of %d [s]" % (th["dry_fuel_pct"], d[0], d[1]))
        s["input_empty"] = d[0] > th["dry_share_max"] * d[1]
        s["starved_why"] = "%d of %d scouts are below %d%% fuel" % (d[0], d[1], th["dry_fuel_pct"])
    else:
        s["fed"].append("scouts' fuel: not measured [s]")
    scans = rates(lambda h: _add(wing_sum("%dh" % h, ("7A",), "Systems Scanned / h"),
                                 wing_sum("%dh" % h, ("7B",), "Surveys & Scans / h")))
    s["figures"]["scans_h"] = scans
    med, f20 = snap_fleet(1, "galaxy_median_min"), snap_fleet(1, "fresh_20m_pct")
    s["figures"]["reading_median_min"], s["figures"]["fresh_20m_pct"] = med, f20
    s["out"].append("systems read an hour %s [w]; readings median age %s, %s read within 20 min [k]" % (
        _triple(scans, "%.0f"), "%.0f min" % med if med is not None else "not measured",
        "%.0f%%" % f20 if f20 is not None else "not measured"))
    stages.append(s)

    # 2 Extract
    s = stage(2, STAGES[1][2])
    fields = _rows(conn, have, ("fields",), SQL_FIELDS)
    herds = _rows(conn, have, ("herds",), SQL_HERDS)
    f_all, f_left = (fields[0] if fields else (None, None))
    h_places, h_animals = (herds[0] if herds else (None, None))
    if f_all:
        s["fed"].append("fields with ore left %d of %d read [g]; herd animals counted %s [g]" % (
            f_left or 0, f_all, "{:,}".format(int(h_animals or 0)) if herds is not None else "not measured"))
        s["input_empty"] = (f_left or 0) == 0 and not (h_animals or 0)
        s["starved_why"] = "no field read holds ore and no herd was counted"
    else:
        s["fed"].append("fields and herds: not measured [g]")
    landed = rates(lambda h: _add(wing_sum("%dh" % h, ("3A", "3B", "3C", "3D", "3E"), "Value / h"),
                                  wing_sum("%dh" % h, ("2A-2B",), "Loot / h")))
    s["figures"]["landed_h"] = landed
    s["out"].append("value landed cr/h %s [w]" % _triple(landed, "{:,.0f}"))
    stages.append(s)

    # 3 Move
    s = stage(3, STAGES[2][2])
    real = None
    work_runs = {h: None for h in WINDOWS}
    moved = {h: None for h in WINDOWS}
    if move_runs is not None and runs is not None:
        newest = {}
        work_runs = {h: 0 for h in WINDOWS}
        moved = {h: 0 for h in WINDOWS}
        for pilot, t, row in move_runs:
            try:
                rj = json.loads(row or "{}")
            except ValueError:
                rj = {}
            notes = rj.get("notes") if isinstance(rj, dict) else None
            work = is_work(notes)
            if t is not None and t >= newest.get(pilot, (0, False))[0]:
                newest[pilot] = (t, work)
            for h in WINDOWS:
                if t is not None and t >= now - h * 3600 and work:
                    work_runs[h] += 1
                    moved[h] += units_moved(notes)
        real = sum(1 for p in movers if p in newest and newest[p][1]
                   and newest[p][0] >= now - th["move_recent_minutes"] * 60)
        s["real"] = real
        if s["ships"]:
            s["idle_share"] = 1.0 - real / float(s["ships"])
            s["idle_note"] = "assigned to a route %d/%d [w]; moved goods in their newest run (ended within %d min) %d/%d [r]; idle %.0f%%" % (
                s["working"], s["ships"], th["move_recent_minutes"], real, s["ships"], 100 * s["idle_share"])
            s["src"].add("r")
    s["figures"].update({"real_work_ships": real, "work_runs": work_runs, "units_moved": moved})
    if stock is not None:
        s["figures"]["waiting_units"], s["figures"]["waiting_value"] = stock["wait_u"], round(stock["wait_v"])
        s["fed"].append("waiting at lockboxes and desk-less storage: %s units worth %s cr [f]%s" % (
            "{:,}".format(stock["wait_u"]), "{:,.0f}".format(stock["wait_v"]),
            "; faction storage 24h %s units (%s cr) [h]" % ("{:+,}".format(growth[0]), "{:+,.0f}".format(growth[1])) if growth else ""))
        short = (supply or {}).get("short")
        if supply is not None:
            s["fed"][-1] += "; supply chains short %d of %d [y]" % (short or 0, sum(supply.values()))
        s["input_empty"] = stock["wait_v"] < th["backlog_value_min"] and not short
        s["starved_why"] = "only %s cr waits to be moved and no supply chain is short" % "{:,.0f}".format(stock["wait_v"])
    else:
        s["fed"].append("stock waiting: not measured [f]")
    bunker = None
    try:
        sla = kpi_engine._compute_bunker_and_supply_sla(conn, str(data)) if "faction_facilities" in have else None
        if sla and sla.get("bunkers"):
            bunker = sla
    except sqlite3.Error:
        bunker = None
    s["figures"]["bunker_avg_pct"] = bunker["bunker_avg_pct"] if bunker else None
    s["out"].append("runs that moved goods /h %s, units /h %s [r]; outpost bunkers %s of target [b]" % (
        _triple({h: (work_runs[h] / float(h)) if work_runs[h] is not None else None for h in WINDOWS}, "%.1f"),
        _triple({h: (moved[h] / float(h)) if moved[h] is not None else None for h in WINDOWS}, "{:,.0f}"),
        "%.0f%%" % bunker["bunker_avg_pct"] if bunker else "not measured"))
    stages.append(s)
    move = s

    # 4 Upgrade
    s = stage(4, STAGES[3][2])
    if stock is not None:
        s["figures"]["raw_at_desks_units"], s["figures"]["raw_at_desks_value"] = stock["raw_u"], round(stock["raw_v"])
        s["fed"].append("raw stock at docked refiner desks: %s units worth %s cr [f]" % (
            "{:,}".format(stock["raw_u"]), "{:,.0f}".format(stock["raw_v"])))
        s["input_empty"] = stock["raw_u"] == 0
        s["starved_why"] = "no raw stock lies at a station a refiner desk is docked at"
    else:
        s["fed"].append("raw stock at the desks: not measured [f]")
    added = rates(lambda h: _add(wing_sum("%dh" % h, ("5A",), "Crafted Value / h", "cr/h"),
                                 wing_sum("%dh" % h, ("5B",), "Workshop Output / h", "cr/h")))
    s["figures"]["value_added_h"] = added
    s["out"].append("value added cr/h %s [w]" % _triple(added, "{:,.0f}"))
    stages.append(s)

    # 5 Sell
    s = stage(5, STAGES[4][2])
    listed = _rows(conn, have, ("cltv_sell_orders",), SQL_SELL_ORDERS)
    l_n, l_v = (int(listed[0][0] or 0), float(listed[0][1] or 0.0)) if listed else (None, None)
    s["figures"]["listed_orders"], s["figures"]["listed_value"] = l_n, l_v
    if stock is not None or listed is not None:
        s["fed"].append("at stations with a desk docked: %s; listed: %s [f, o]" % (
            "%s units worth %s cr" % ("{:,}".format(stock["desk_u"]), "{:,.0f}".format(stock["desk_v"])) if stock else "not measured",
            "%d orders worth %s cr" % (l_n, "{:,.0f}".format(l_v)) if listed is not None else "not measured"))
        if stock is not None and listed is not None:
            s["input_empty"] = stock["desk_u"] == 0 and l_n == 0
            s["starved_why"] = "no stock lies at a desk station and nothing is listed"
    else:
        s["fed"].append("desk stock and listings: not measured [f, o]")
    cash = rates(lambda h: snap_fleet(h, "realized_rev_h"))
    produced = {h: _add(landed[h], added[h]) for h in WINDOWS}
    conv = {h: (cash[h] / produced[h]) if cash[h] is not None and produced[h] else None for h in WINDOWS}
    s["figures"].update({"outside_cash_h": cash, "value_produced_h": produced, "cash_conversion": conv})
    s["out"].append("outside cash cr/h %s [k]; cash conversion %s [k/w]" % (
        _triple(cash, "{:,.0f}"), _triple({h: 100 * conv[h] if conv[h] is not None else None for h in WINDOWS}, "%.0f%%")))
    if l_v is not None and conv[6] is not None:
        s["piling"] = l_v >= th["listed_value_min"] and conv[6] < th["cash_conversion_min"]
        s["blocked_why"] = "%s cr stands listed but outside cash over 6 h is %s cr/h, %.0f%% of the value produced" % (
            "{:,.0f}".format(l_v), "{:,.0f}".format(cash[6]), 100 * conv[6])
    stages.append(s)

    # 6 Serve
    s = stage(6, STAGES[5][2])
    tele = _rows(conn, have, ("station_telemetry",), SQL_TELEMETRY)
    stores = []                                       # (name, percent) of every base fuel store
    venues = [0, 0]
    for base, name, kind, fuel, max_fuel, cond, hull, max_hull, sat, total in tele or []:
        if max_fuel:
            stores.append(("station tank", 100.0 * float(fuel or 0) / float(max_fuel)))
        if total:
            venues[0] += int(sat or 0)
            venues[1] += int(total)
    for b in (bunker or {}).get("bunkers") or []:
        stores.append(("outpost bunker", float(b["pct"])))
    short_of = []
    if stores:
        empty = [p for _k, p in stores if p < th["tank_empty_pct"]]
        s["fed"].append("base fuel %s [b]" % ", ".join("%s %.0f%%" % (k, p) for k, p in stores))
        s["input_empty"] = bool(empty)
        if empty:
            short_of.append("%d of %d base fuel stores are below %.0f%%" % (len(empty), len(stores), th["tank_empty_pct"]))
    else:
        s["fed"].append("base fuel: not measured [b]")
    if venues[1]:
        share = 100.0 * venues[0] / venues[1]
        s["figures"]["venues_stocked_pct"] = share
        s["fed"].append("venues stocked %d of %d (%.0f%%) [t]" % (venues[0], venues[1], share))
        s["input_empty"] = bool(s["input_empty"]) or share < th["venues_stocked_min_pct"]
        if share < th["venues_stocked_min_pct"]:
            short_of.append("only %.0f%% of the built venues are stocked" % share)
    s["starved_why"] = " and ".join(short_of)
    s["figures"]["fuel_stores_pct"] = [round(p, 1) for _k, p in stores]

    def revenue(h):
        rows = _rows(conn, have, ("station_revenue_log",), SQL_REVENUE, (int(now - h * 3600),))
        if rows is None:
            return None
        return {str(k): float(v or 0) / h for k, v in rows}
    rev = rates(revenue)
    tour = {h: (rev[h].get("faction.tourism_revenue", 0.0) if rev[h] is not None else None) for h in WINDOWS}
    fuel_rev = {h: (rev[h].get("faction.station_revenue", 0.0) if rev[h] is not None else None) for h in WINDOWS}
    liners = rates(lambda h: wing_sum("%dh" % h, ("6B",), "Revenue / h"))
    appeal = kpi_numbers(((wings.get("6h") or {}).get("8A") or {}).get("kpis"), "Live Appeal")
    s["figures"].update({"tourism_h": tour, "refuel_h": fuel_rev, "liners_h": liners,
                         "appeal_live_built": appeal[0][:2] if appeal and len(appeal[0]) >= 2 else None})
    s["out"].append("tourism cr/h %s, refuel cr/h %s [v]; liners cr/h %s [w]; Appeal live %s [w]" % (
        _triple(tour, "{:,.0f}"), _triple(fuel_rev, "{:,.0f}"), _triple(liners, "{:,.0f}"),
        "%.0f of %.0f built" % tuple(appeal[0][:2]) if appeal and len(appeal[0]) >= 2 else "not measured"))
    stages.append(s)

    # 7 Protect
    s = stage(7, STAGES[6][2])
    d = dry(STAGES[6][2])
    s["figures"]["dry"] = d
    if d:
        s["fed"].append("guards below %d%% fuel: %d of %d [s]" % (th["dry_fuel_pct"], d[0], d[1]))
        s["input_empty"] = d[0] > th["dry_share_max"] * d[1]
        s["starved_why"] = "%d of %d guards are below %d%% fuel" % (d[0], d[1], th["dry_fuel_pct"])
    else:
        s["fed"].append("guards' fuel: not measured [s]")
    losses = rates(lambda h: (lambda r: None if r is None else float(r[0][0] or 0))(
        _rows(conn, have, ("stats_pilot_hour",), SQL_LOSSES, (int(now - h * 3600) // 3600 * 3600,))))
    conds = ["%s %s, hull %.0f%%" % (k, c, 100.0 * float(hu or 0) / float(mh)) for _b, _n, k, _f, _m, c, hu, mh, _s, _t in tele or [] if mh]
    s["figures"]["hulls_lost"] = losses
    s["out"].append("hulls lost (whole fleet) %s [p]; bases: %s [t]" % (
        _triple(losses, "%.0f"), "; ".join(conds) if conds else "not measured"))
    stages.append(s)

    # 8 Reinvest
    s = stage(8, STAGES[7][2])
    fl = floors(wallet_path)
    tr = _rows(conn, have, ("faction",), SQL_TREASURY)
    treasury = _num(tr[0][0]) if tr else None
    s["figures"].update({"treasury": treasury, "floors": fl})
    if treasury is not None and fl:
        parts = ", ".join("%s %s" % (k.split("_")[0].lower() + " floor", "{:,}".format(v)) for k, v in sorted(fl.items()))
        s["fed"].append("treasury %s cr against %s [c]" % ("{:,.0f}".format(treasury), parts))
        if "FUND_FLOOR" in fl:
            s["input_empty"] = treasury < fl["FUND_FLOOR"]
            s["starved_why"] = "the treasury holds %s cr, under the %s cr floor below which no upgrade is funded" % (
                "{:,.0f}".format(treasury), "{:,}".format(fl["FUND_FLOOR"]))
    else:
        s["fed"].append("treasury against its floors: not measured [c]")
    th_rows = _rows(conn, have, ("stats_money_hour",), SQL_TREASURY_HOURS, (int(now - 48 * 3600),))
    t_change = None
    if th_rows and len(th_rows) >= 2:
        newest_h, newest_v = th_rows[-1]
        older = [r for r in th_rows if r[0] <= newest_h - 23 * 3600]
        if older:
            t_change = float(newest_v) - float(older[-1][1])
    queue = _json(data / "fleet" / "upgrade_queue.json", None)
    q_rows = queue.get("queue") if isinstance(queue, dict) else queue
    waiting = served = None
    oldest = None
    if isinstance(q_rows, list):
        waiting = [r for r in q_rows if isinstance(r, dict) and r.get("state") in WAITING]
        served = {h: sum(1 for r in q_rows if isinstance(r, dict) and r.get("state") == "done"
                         and float(r.get("updated_at") or 0) >= now - h * 3600) for h in WINDOWS}
        made = [float(r.get("created_at") or 0) for r in waiting if r.get("created_at")]
        oldest = (now - min(made)) / 3600.0 if made else None
    s["figures"].update({"treasury_change_24h": t_change, "upgrades_waiting": len(waiting) if waiting is not None else None,
                         "upgrades_served": served})
    s["out"].append("treasury 24h %s [c]; upgrades waiting %s, served %s [u]" % (
        "{:+,.0f} cr".format(t_change) if t_change is not None else "not measured",
        ("%d (oldest %.0f h)" % (len(waiting), oldest) if oldest is not None else str(len(waiting))) if waiting is not None else "not measured",
        _triple(served, "%d") if served is not None else "not measured"))
    stages.append(s)

    # Extract piles up when stock waits outside the desks and the movers do not move it
    ext = stages[1]
    if stock is not None and move.get("idle_share") is not None:
        ext["piling"] = stock["wait_v"] >= th["backlog_value_min"] and move["idle_share"] > th["idle_share_max"] \
            and (growth is None or growth[0] >= 0)
        ext["blocked_why"] = "%s cr of stock waits outside the desks while %.0f%% of the movers moved nothing" % (
            "{:,.0f}".format(stock["wait_v"]), 100 * move["idle_share"])

    for st in stages:
        decide(st)
    limit = rate_limiting(stages)
    return {"now": now, "stages": stages, "limit": limit, "ages": ages, "thresholds": dict(THRESHOLDS)}


def decide(st):
    """The state word of one stage from its measured figures (RULES)."""
    th = THRESHOLDS
    measured = [st.get("idle_share"), st.get("input_empty"), st.get("piling"), st.get("last_start_min")]
    if st["n"] == 8:
        measured = [st.get("input_empty")]
    if all(m is None for m in measured):
        st["state"], st["why"] = "not measured", "the store holds no record for this stage's figures"
        return
    if st.get("ships") and st.get("last_start_min") is not None and st["last_start_min"] > th["down_minutes"]:
        st["state"] = "DOWN"
        st["why"] = "no run of its ships started in the last %.0f min (limit %d)" % (st["last_start_min"], th["down_minutes"])
    elif st.get("input_empty"):
        st["state"], st["why"] = "STARVED", st.get("starved_why", "its input is empty")
    elif st.get("piling"):
        st["state"], st["why"] = "BLOCKED", st.get("blocked_why", "its output piles up")
    elif st.get("idle_share") is not None and st["idle_share"] > th["idle_share_max"]:
        st["state"] = "IDLE"
        if st.get("idle_note"):
            st["why"] = "only %d of %d movers moved goods in their newest run within %d min (%.0f%% idle, limit %.0f%%)" % (
                st.get("real", 0), st["ships"], th["move_recent_minutes"], 100 * st["idle_share"], 100 * th["idle_share_max"])
        else:
            st["why"] = "%d of %d ships (%.0f%%) have no work, above the %.0f%% limit" % (
                st["idle"], st["ships"], 100 * st["idle_share"], 100 * th["idle_share_max"])
    else:
        st["state"], st["why"] = "OK", "fed, working and its output taken away"


def rate_limiting(stages):
    """The stage the most stages name (RULES): STARVED names its feeder, BLOCKED its taker, DOWN and IDLE themselves;
    among equals the first in chain order. None when every measured stage is OK."""
    by_n = {st["n"]: st for st in stages}
    named = {}                                   # stage number -> the stages that name it, in chain order
    for st in stages:
        if st["state"] not in NOT_OK:
            continue
        n = st["n"]
        target = FEEDER[n] if st["state"] == "STARVED" else (TAKER.get(n, n) if st["state"] == "BLOCKED" else n)
        named.setdefault(target, []).append(st)
    if not named:
        return None
    n = min(named, key=lambda k: (-len(named[k]), k))
    lim, by = by_n[n], named[n]
    others = [st for st in by if st["n"] != n]
    if not others:                               # only its own state speaks
        return {"n": n, "name": lim["name"], "via": n, "named_by": [n], "why": "%s: %s" % (lim["state"], lim["why"])}
    said = []
    for st in by:
        if st["n"] == n:
            said.append("it is %s itself (%s)" % (st["state"], st["why"]))
        elif st["state"] == "STARVED":
            said.append("%d %s is STARVED (%s) and %d %s should feed it" % (st["n"], st["name"], st["why"], n, lim["name"]))
        else:
            said.append("%d %s is BLOCKED (%s) and %d %s should take its output" % (st["n"], st["name"], st["why"], n, lim["name"]))
    if all(st["n"] != n for st in by):           # the stage itself reads OK or is not measured: say so
        said.append("%d %s itself reads %s (%s)" % (n, lim["name"], lim["state"], lim["why"]))
    head = "%d stages name it: " % len(by) if len(by) > 1 else ""
    return {"n": n, "name": lim["name"], "via": others[0]["n"], "named_by": [st["n"] for st in by], "why": head + "; ".join(said)}


# ----------------------------------------------------------------------------------------------------- printing

def _triple(values, fmt):
    """'1h a | 6h b | 24h c' with `not measured` for a window without a record."""
    def one(v):
        if v is None:
            return "n/m"
        return (fmt.format(v) if "{" in fmt else fmt % v)
    return " | ".join("%dh %s" % (h, one(values.get(h))) for h in WINDOWS)


def _age(seconds):
    return "not measured" if seconds is None else ("%.0f min old" % (seconds / 60.0))


def render(result):
    out = []
    now = result["now"]
    out.append("VALUE CHAIN | %s UTC | the plant runs at the pace of its slowest stage: is each stage fed, working, "
               "its output taken away? | idle share and cash conversion first" % time.strftime("%Y-%m-%d %H:%M", time.gmtime(now)))
    sell = next(st for st in result["stages"] if st["n"] == 5)
    conv = sell["figures"].get("cash_conversion") or {}
    out.append("CASH CONVERSION (outside cash / value produced; value in storage is not income): %s" % _triple(
        {h: 100 * conv[h] if conv.get(h) is not None else None for h in WINDOWS}, "%.0f%%"))
    for st in result["stages"]:
        if st.get("idle_note"):
            work = st["idle_note"]
        elif st.get("ships") is not None:
            work = "ships at work %d/%d, idle %.0f%% [w]" % (st["working"], st["ships"], 100 * (st["idle"] / float(st["ships"])) if st["ships"] else 0)
        elif st["n"] == 8:
            work = "no ships: the treasury and the upgrade queue"
        else:
            work = "ships: not measured [w]"
        if st["n"] == 6:
            work += " (the liners; our bases have no ships)"
        if st.get("last_start_min") is not None and st["n"] != 8:
            work += "; newest run started %.0f min ago [r]" % st["last_start_min"]
        out.append("%d %-8s %-12s %s" % (st["n"], st["name"], st["state"], work))
        out.append("    fed:    %s" % "; ".join(st["fed"]))
        out.append("    output: %s" % "; ".join(st["out"]))
    bad = [st for st in result["stages"] if st["state"] in NOT_OK]
    nm = [st for st in result["stages"] if st["state"] == "not measured"]
    out.append("NOT OK, in chain order: %s%s" % (
        ", ".join("%d %s %s%s" % (st["n"], st["name"], st["state"],
                                  " (-> %d)" % FEEDER[st["n"]] if st["state"] == "STARVED" else
                                  (" (-> %d)" % TAKER[st["n"]] if st["state"] == "BLOCKED" and TAKER.get(st["n"], st["n"]) != st["n"] else ""))
                  for st in bad) or "none",
        "; not measured: %s" % ", ".join("%d %s" % (st["n"], st["name"]) for st in nm) if nm else ""))
    ages = result["ages"]
    th = result["thresholds"]
    out.append("LEGEND (n/m = not measured: the store holds no record; rates are per hour over the last 1, 6, 24 h):")
    out.append("  [w] table wing_kpis, kpi_engine's wing scorecards (ships now; rates per window), %s; [k] data/fleet/kpi_snapshot.json "
               "(kpi_engine: outside cash = accounting's realized revenue; reading ages now), %s" % (
                   _age(ages.get("wing_kpis")), _age(ages.get("kpi_snapshot"))))
    out.append("  [s] table ships (fuel now), %s; [r] table runs (finished runs, notes in runs.row: a run moved goods when a note "
               "names a job done; a docked watch is not one); [g] tables fields, herds (newest census)" % _age(ages.get("ships")))
    out.append("  [f] tables faction_storage + holdings now, valued at kpi_engine fair prices; desk = a station a ship of %s is "
               "docked at; [h] stock_hour (division Faction); [y] view supply_status; [o] table cltv_sell_orders" % "/".join(DESK_WINGS))
    out.append("  [b] station_telemetry tanks + outpost bunkers vs kpi_engine target; [t] station_telemetry (venues, condition); "
               "[v] station_revenue_log; [p] stats_pilot_hour ships_lost; [c] faction.treasury, wallet.py floors, stats_money_hour; "
               "[u] data/fleet/upgrade_queue.json")
    out.append("  thresholds: " + ", ".join("%s %s" % (k, v) for k, v in th.items()))
    lim = result["limit"]
    if lim is None:
        out.append("RATE-LIMITING STAGE: none -- every measured stage reads OK%s" % (
            " (not measured: %s)" % ", ".join(st["name"] for st in nm) if nm else ""))
    else:
        out.append("RATE-LIMITING STAGE: %d %s -- %s." % (lim["n"], lim["name"], lim["why"]))
    return out


def as_json(result):
    def clean(v):
        if isinstance(v, set):
            return sorted(v)
        if isinstance(v, dict):
            return {str(k): clean(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [clean(x) for x in v]
        return v
    return json.dumps(clean(result), indent=1, sort_keys=True)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    value = lambda name, default: args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else default
    if "-h" in args or "--help" in args:
        print(__doc__)
        return 0
    root = Path(value("--root", str(HERE.parent)))
    data = Path(value("--data", DATA_DEFAULT))
    db = data / "store" / "read.db"
    if not db.is_file():
        print("VALUE CHAIN | no read copy at %s: the service `store` has not published one yet" % db)
        return 1
    conn = worldcache.ro_db(str(db))
    try:
        result = build(conn, data, repo_root=root.parent if root.name == "game" else root)
    finally:
        conn.close()
    if "--json" in args:
        print(as_json(result))
    else:
        print("\n".join(render(result)))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
