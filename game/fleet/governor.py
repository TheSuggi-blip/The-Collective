#!/usr/bin/env python3
"""governor.py -- bounded profit governor for route max_ships and whitelisted operator policy knobs.

WHAT: reads route earnings (vph_12h when present, else cph_12h), live ships, role plans, policy
      (game/governor-policy.json), and decision history (<data>/fleet/governor.jsonl), then decides
      bounded per-role adjustments to route max_ships:
        - shrinks losing routes (vph < shrink_if_vph_below over >= min_runs), never below floor,
          never protected supply/fuel/upkeep routes
        - grows paying routes (vph > grow_if_vph_above over >= min_runs) that sit at their cap
          (ships on route >= max_ships)
        - caps each change at step_pct per pass, caps fleet-wide moves at max_moves_per_hour,
          enforces per-route cooldown_min, and trips a circuit breaker (leaving the route alone
          and flagging it) when repeated changes fail to improve vph
      Changes are applied ONLY via fill.raise_cap (never editing plan files or commanding ships).
      Also implements the bounded operator `knob` whitelist (list, get, set with git commit as
      Trinity <trinity@suggi-workspace.dev>).

RULES:
  - Never sends game commands; changes only route max_ships via fill.raise_cap (or whitelisted
    policy JSON keys via `knob set`).
  - Dry-run mode logs decisions to <data>/fleet/governor.jsonl without touching route files.
  - Kill switch: <data>/fleet/governor.off makes `run` do nothing and say so.
  - `show` is read-only: it previews decisions without writing files or appending logs.

Usage:
  governor.py [show|run] [--data DIR] [--root DIR]
  governor.py knob list [--root DIR]
  governor.py knob get <name> [--root DIR]
  governor.py knob set <name> <value> [--root DIR]

Stdlib only. ASCII only.
"""

import calendar
import copy
import fcntl
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.parse
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

DEFAULT_POLICY = {
    "mode": "dry-run",
    "window": "12h",
    "min_runs": 20,
    "step_pct": 10,
    "max_moves_per_hour": 40,
    "cooldown_min": 60,
    "breaker": {"changes": 3, "hours": 6},
    "protected": [
        "park",
        "home-sol-central",
        "fit-network",
        "store-hold-sol-central-far",
        "buy-autocannon-rounds-node-beta",
        "buy-autocannon-rounds-central-nexus",
        "buy-autocannon-rounds-the-anvil",
        "rearm-pulse-laser-central-nexus",
        "load-plasma-ammo-nova-terra",
        "buy-plasma-ammo-central-nexus",
        "give-mining-laser-sol-central",
        "give-drone-stores-node-beta",
        "give-drone-stores-experiment",
        "give-drone-stores-synchrony",
        "give-drone-stores-central-nexus",
        "give-drone-stores-node-alpha",
        "give-drone-stores-first-step",
        "give-drone-stores-crucible",
        "give-drone-stores-hexstar",
        "give-miner-stores-experiment",
        "give-miner-stores-node-beta",
        "give-miner-stores-synchrony",
        "guard-ironhollow-fading-signal",
        "guard-schedar-belt",
        "guard-ironhollow-echo-ejecta",
        "guard-garnet-belt",
        "guard-achernar-belt",
        "guard-marfik-emission-nebula",
    ],
    "floors": {
        "haul-network": 15,
        "census-network": 8,
        "mine-network": 10,
        "hunt-network": 10,
        "hunt-network-packs": 4,
        "bursar-network": 10,
        "passenger-network": 4,
    },
    "grow_if_vph_above": 500,
    "shrink_if_vph_below": 0,
}

KNOBS = {
    "governor.mode": {
        "file": "game/governor-policy.json",
        "rel_game": "governor-policy.json",
        "key": "mode",
        "kind": "enum",
        "choices": ("dry-run", "on"),
    },
    "governor.step_pct": {
        "file": "game/governor-policy.json",
        "rel_game": "governor-policy.json",
        "key": "step_pct",
        "kind": "int",
        "min": 1,
        "max": 25,
    },
    "governor.max_moves_per_hour": {
        "file": "game/governor-policy.json",
        "rel_game": "governor-policy.json",
        "key": "max_moves_per_hour",
        "kind": "int",
        "min": 0,
        "max": 100,
    },
    "governor.grow_if_vph_above": {
        "file": "game/governor-policy.json",
        "rel_game": "governor-policy.json",
        "key": "grow_if_vph_above",
        "kind": "int",
        "min": 0,
        "max": 5000,
    },
    "governor.shrink_if_vph_below": {
        "file": "game/governor-policy.json",
        "rel_game": "governor-policy.json",
        "key": "shrink_if_vph_below",
        "kind": "int",
        "min": -2000,
        "max": 1000,
    },
    "upgrades.t1_floor": {
        "file": "game/upgrade-policy.json",
        "rel_game": "upgrade-policy.json",
        "key": "t1_treasury_floor_cr",
        "kind": "int",
        "min": 100000,
        "max": 10000000,
    },
    "upgrades.t2_floor": {
        "file": "game/upgrade-policy.json",
        "rel_game": "upgrade-policy.json",
        "key": "treasury_floor_cr",
        "kind": "int",
        "min": 500000,
        "max": 20000000,
    },
    "pirates.mine_hours": {
        "file": "game/mine-policy.json",
        "rel_game": "mine-policy.json",
        "key": "pirate_avoid_hours",
        "kind": "int",
        "min": 1,
        "max": 12,
    },
    "pirates.hunt_hours": {
        "file": "game/hunt-policy.json",
        "rel_game": "hunt-policy.json",
        "key": "pirate_avoid_hours",
        "kind": "int",
        "min": 1,
        "max": 12,
    },
    "pirates.haul_quiet_hours": {
        "file": "game/haul-policy.json",
        "rel_game": "haul-policy.json",
        "key": "own_hub_stronghold_quiet_hours",
        "kind": "int",
        "min": 1,
        "max": 12,
    },
    "mining.relocate_max_jumps": {
        "file": "game/mine-policy.json",
        "rel_game": "mine-policy.json",
        "key": "relocate_max_jumps",
        "kind": "int",
        "min": 2,
        "max": 30,
    },
    "hunting.relocate_max_jumps": {
        "file": "game/hunt-policy.json",
        "rel_game": "hunt-policy.json",
        "key": "relocate_max_jumps",
        "kind": "int",
        "min": 2,
        "max": 30,
    },
}

DEFAULT_AUTHOR = "Trinity"
VALID_WINDOWS = ("4h", "12h", "24h")


def default_policy():
    """Return a deep copy of the default governor policy."""
    return copy.deepcopy(DEFAULT_POLICY)


def default_data():
    """Return the fleet data folder (division.DATA when available, else env/default)."""
    try:
        import division
        return division.DATA
    except Exception:
        return os.environ.get("FLEET_DATA_ROOT") or "/srv/collective/data"


def resolve_roots(root=None):
    """Return (game_dir, repo_dir). Accepts either the repository root or its game/ folder."""
    if not root:
        game = Path(__file__).resolve().parent.parent
        return game, game.parent
    p = Path(root).resolve()
    if (p / "game").is_dir() and not (p / "routes").is_dir():
        return p / "game", p
    if p.name == "game" or (p / "routes").is_dir() or (p / "governor-policy.json").is_file():
        return p, p.parent
    if (p / ".git").exists():
        return p / "game", p
    return p, p.parent


def _num(val):
    """Return float(val) for int/float (excluding bool), else None."""
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    return None


def _parse_ts(val):
    """Parse epoch int/float or ISO-8601 UTC timestamp string into epoch float; None if invalid."""
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    if isinstance(val, str) and len(val) >= 19:
        try:
            return float(calendar.timegm(time.strptime(val[:19], "%Y-%m-%dT%H:%M:%S")))
        except ValueError:
            return None
    return None


def _iso_utc(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _ship_route(ship):
    """Extract the route id a ship currently flies from its `flies` (or `route`) field."""
    if not isinstance(ship, dict):
        return None
    flies = ship.get("flies")
    if flies is None:
        flies = ship.get("route")
    if not isinstance(flies, str):
        return None
    flies = flies.strip()
    if not flies or flies.startswith("hand "):
        return None
    if " " in flies:
        kind, rest = flies.split(" ", 1)
        if kind == "census":
            return None
        return rest.strip() or None
    return flies


def _row_vph(row, window):
    """Return (value_per_ship_hour, metric_label) preferring vph_<window> over cph_<window>."""
    if not isinstance(row, dict):
        return None, "vph"
    for key, label in (("vph_" + window, "vph"), ("vph", "vph"), ("cph_" + window, "cph"), ("cph", "cph")):
        if key in row:
            val = _num(row.get(key))
            if val is not None:
                return val, label
    return None, "vph"


def _row_runs(row, window):
    """Return integer run count for `window` from a route_earnings row."""
    if not isinstance(row, dict):
        return 0
    for key in ("runs_" + window, "runs"):
        val = _num(row.get(key))
        if val is not None:
            return int(val)
    return 0


def _normalize_plans(plans):
    """Normalize plans into {role: [route_id, ...]} preserving order."""
    out = {}
    if not isinstance(plans, dict):
        return out
    for role, spec in plans.items():
        if isinstance(spec, dict):
            ids = spec.get("routes") or []
        elif isinstance(spec, (list, tuple, set)):
            ids = list(spec)
        else:
            ids = []
        seen = set()
        clean = []
        for rid in ids:
            if isinstance(rid, str) and rid and rid not in seen:
                seen.add(rid)
                clean.append(rid)
        out[str(role)] = clean
    return out


def _is_applied_move(entry):
    """True when a history record represents an actual applied max_ships change."""
    if not isinstance(entry, dict):
        return False
    if entry.get("mode", "on") != "on":
        return False
    if not entry.get("applied", True):
        return False
    src, dst = entry.get("from"), entry.get("to")
    if not isinstance(src, int) or isinstance(src, bool):
        return False
    if not isinstance(dst, int) or isinstance(dst, bool):
        return False
    return src != dst


def decide(rows, ships, plans, policy, history, now):
    """Pure decision function: compute bounded max_ships adjustments per role.

    Args:
        rows: list of dicts (or {route: dict}) combining route_earnings and route metadata
              (route/id, vph_<w> optional, cph_<w>, runs_<w>, max_ships, optional status/once/park).
        ships: list of ship dicts (pilot/name, role, flies/route, optional activity/status).
        plans: {role: [route_id, ...]} or {role: {"routes": [route_id, ...]}}.
        policy: policy dict (mode, window, min_runs, step_pct, max_moves_per_hour, cooldown_min,
                breaker, protected, floors, grow_if_vph_above, shrink_if_vph_below).
        history: list of prior decision dicts (from governor.jsonl).
        now: current UTC epoch seconds (int/float) or ISO-8601 UTC string (None -> time.time()).

    Returns:
        list of decision dicts with keys:
        time, mode, route, role, from, to, vph, runs, reason (plus flagged=True on breaker trip).
    """
    now_ts = _parse_ts(now) if now is not None else time.time()
    if now_ts is None:
        now_ts = time.time()
    stamp = _iso_utc(now_ts)

    pol = default_policy()
    if isinstance(policy, dict):
        pol.update(policy)
    mode = str(pol.get("mode") or "dry-run")
    window = str(pol.get("window") or "12h")
    if window not in VALID_WINDOWS:
        window = "12h"
    min_runs = int(pol.get("min_runs", 20))
    step_pct = float(pol.get("step_pct", 10))
    max_moves_per_hour = max(0, int(pol.get("max_moves_per_hour", 40)))
    cooldown_s = max(0.0, float(pol.get("cooldown_min", 60)) * 60.0)
    breaker = pol.get("breaker") if isinstance(pol.get("breaker"), dict) else {}
    breaker_changes = max(0, int(breaker.get("changes", 3)))
    breaker_hours = max(0.0, float(breaker.get("hours", 6)))
    breaker_window_s = breaker_hours * 3600.0
    protected = set(str(r) for r in (pol.get("protected") or ()))
    floors = pol.get("floors") if isinstance(pol.get("floors"), dict) else {}
    grow_above = float(pol.get("grow_if_vph_above", 500))
    shrink_below = float(pol.get("shrink_if_vph_below", 0))

    row_map = {}
    if isinstance(rows, dict):
        for rid, row in rows.items():
            if isinstance(row, dict):
                row_map[str(rid)] = row
    else:
        for row in rows or ():
            if not isinstance(row, dict):
                continue
            rid = row.get("route") or row.get("id")
            if isinstance(rid, str) and rid:
                row_map[rid] = row

    plan_map = _normalize_plans(plans)
    route_roles = defaultdict(list)
    for role in sorted(plan_map):
        for rid in plan_map[role]:
            route_roles[rid].append(role)

    fleet_on = Counter()
    role_on = Counter()
    for ship in ships or ():
        if not isinstance(ship, dict):
            continue
        rid = _ship_route(ship)
        if not rid:
            continue
        fleet_on[rid] += 1
        role = ship.get("role")
        if isinstance(role, str) and role:
            role_on[(role, rid)] += 1

    # Assign each route in at least one plan to a single primary role (most ships on it, tie-break alpha).
    by_role = defaultdict(list)
    for rid, roles_for_rid in route_roles.items():
        primary = min(roles_for_rid, key=lambda r: (-role_on.get((r, rid), 0), r))
        by_role[primary].append(rid)

    # Index applied historical moves up to now_ts.
    hist_by_route = defaultdict(list)
    used_moves = 0
    for entry in history or ():
        if not _is_applied_move(entry):
            continue
        ts = _parse_ts(entry.get("time"))
        if ts is None or ts > now_ts:
            continue
        rid = entry.get("route")
        if isinstance(rid, str) and rid:
            hist_by_route[rid].append((ts, entry))
        if now_ts - ts < 3600.0:
            used_moves += abs(int(entry["to"]) - int(entry["from"]))
    for rid in hist_by_route:
        hist_by_route[rid].sort(key=lambda pair: pair[0])

    candidates = []
    flagged = []

    for role in sorted(by_role):
        for rid in sorted(by_role[role]):
            row = row_map.get(rid)
            if not row:
                continue
            if row.get("status") == "off" or row.get("once") or row.get("park") or rid == "park":
                continue
            cap = row.get("max_ships")
            if not isinstance(cap, int) or isinstance(cap, bool) or cap <= 0:
                continue
            vph, metric = _row_vph(row, window)
            runs = _row_runs(row, window)
            if vph is None or runs < min_runs:
                continue

            on_it = fleet_on.get(rid, 0)
            direction = None
            floor = 1
            if vph < shrink_below:
                if rid in protected:
                    continue
                raw_floor = floors.get(rid, 1)
                try:
                    floor = max(1, int(raw_floor))
                except (TypeError, ValueError):
                    floor = 1
                if cap <= floor:
                    continue
                direction = "shrink"
            elif vph > grow_above and on_it >= cap:
                direction = "grow"
            else:
                continue

            rhist = hist_by_route.get(rid, [])
            in_win = [(ts, e) for ts, e in rhist if 0.0 <= now_ts - ts <= breaker_window_s]
            if breaker_changes > 0 and len(in_win) >= breaker_changes:
                recent = in_win[-breaker_changes:]
                first_vph = _num(recent[0][1].get("vph"))
                if first_vph is None or vph <= first_vph:
                    flagged.append({
                        "time": stamp,
                        "mode": mode,
                        "route": rid,
                        "role": role,
                        "from": cap,
                        "to": cap,
                        "vph": round(vph, 1),
                        "runs": int(runs),
                        "reason": "breaker: %d changes in %gh without %s improvement (%s -> %.1f)"
                                  % (len(in_win), breaker_hours, metric,
                                     "%.1f" % first_vph if first_vph is not None else "?", vph),
                        "flagged": True,
                    })
                    continue

            if cooldown_s > 0.0 and rhist:
                last_ts = rhist[-1][0]
                if 0.0 <= now_ts - last_ts < cooldown_s:
                    continue

            if step_pct <= 0.0:
                continue
            raw_step = (cap * int(step_pct)) // 100 if float(step_pct).is_integer() else int(cap * step_pct / 100.0)
            step = max(1, raw_step)

            if direction == "shrink":
                target = max(floor, cap - step)
                if target >= cap:
                    continue
                reason = "shrink: %s %.1f < %g (runs %d)" % (metric, vph, shrink_below, runs)
                priority = shrink_below - vph
            else:
                target = cap + step
                reason = "grow: %s %.1f > %g at cap %d/%d (runs %d)" % (metric, vph, grow_above, on_it, cap, runs)
                priority = vph - grow_above

            candidates.append({
                "role": role,
                "route": rid,
                "direction": direction,
                "cap": cap,
                "target": target,
                "floor": floor,
                "vph": vph,
                "runs": runs,
                "reason": reason,
                "priority": priority,
            })

    remaining = max(0, max_moves_per_hour - used_moves)
    candidates.sort(key=lambda c: (-c["priority"], c["role"], c["route"]))
    decisions = []
    for c in candidates:
        if remaining <= 0:
            break
        cap = c["cap"]
        delta = abs(c["target"] - cap)
        if delta > remaining:
            delta = remaining
            target = max(c["floor"], cap - delta) if c["direction"] == "shrink" else cap + delta
            delta = abs(target - cap)
        else:
            target = c["target"]
        if delta <= 0:
            continue
        remaining -= delta
        decisions.append({
            "time": stamp,
            "mode": mode,
            "route": c["route"],
            "role": c["role"],
            "from": cap,
            "to": target,
            "vph": round(c["vph"], 1),
            "runs": int(c["runs"]),
            "reason": c["reason"],
        })

    flagged.sort(key=lambda d: (d["role"], d["route"]))
    decisions.extend(flagged)
    return decisions


# ---- I/O helpers (policy, read.db, plans, history, kill switch)

def load_policy(root=None):
    """Read game/governor-policy.json merged over defaults."""
    game_dir, _repo_dir = resolve_roots(root)
    pol = default_policy()
    path = game_dir / "governor-policy.json"
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                pol.update(raw)
        except (OSError, ValueError):
            pass
    return pol


def kill_switch_path(data):
    return Path(data) / "fleet" / "governor.off"


def history_path(data):
    return Path(data) / "fleet" / "governor.jsonl"


def load_history(data, limit=None):
    """Read decision entries from <data>/fleet/governor.jsonl."""
    path = history_path(data)
    if not path.is_file():
        return []
    out = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    out.append(obj)
    except OSError:
        return []
    if limit is not None and limit >= 0:
        return out[-limit:] if limit > 0 else []
    return out


def append_history(data, entries):
    """Append decision dicts as JSON lines to <data>/fleet/governor.jsonl."""
    if not entries:
        return
    path = history_path(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="ascii") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            for entry in entries:
                row = {
                    "time": entry.get("time"),
                    "mode": entry.get("mode"),
                    "route": entry.get("route"),
                    "role": entry.get("role"),
                    "from": entry.get("from"),
                    "to": entry.get("to"),
                    "vph": entry.get("vph"),
                    "runs": entry.get("runs"),
                    "reason": entry.get("reason"),
                }
                if entry.get("flagged"):
                    row["flagged"] = True
                if "applied" in entry and entry["applied"] is False:
                    row["applied"] = False
                handle.write(json.dumps(row, separators=(",", ":"), ensure_ascii=True) + "\n")
            handle.flush()
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def open_ro_db(data):
    """Open <data>/store/read.db read-only and immutable, or return None if missing."""
    path = Path(data) / "store" / "read.db"
    if not path.is_file():
        return None
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    uri = "file:%s?mode=ro&immutable=1" % urllib.parse.quote(str(resolved))
    return sqlite3.connect(uri, uri=True, timeout=3.0)


def _query_dicts(conn, sql, params=()):
    cur = conn.execute(sql, params)
    cols = [d[0] for d in (cur.description or ())]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def load_live_state(root, data):
    """Load (rows, ships, plans, error) from read.db plus live route/plan JSON files."""
    game_dir, _repo_dir = resolve_roots(root)
    conn = open_ro_db(data)
    if conn is None:
        return [], [], {}, "no read copy at %s" % (Path(data) / "store" / "read.db")
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
        earnings = _query_dicts(conn, "SELECT * FROM route_earnings") if "route_earnings" in tables else []
        route_meta = {}
        if "routes" in tables:
            for r in _query_dicts(conn, "SELECT * FROM routes"):
                rid = r.get("id")
                if isinstance(rid, str) and rid:
                    route_meta[rid] = r
        ships = _query_dicts(conn, "SELECT * FROM ships") if "ships" in tables else []
        db_plans = defaultdict(list)
        if "plan_routes" in tables:
            for r in conn.execute("SELECT role, route FROM plan_routes ORDER BY role, n").fetchall():
                if r[0] and r[1]:
                    db_plans[str(r[0])].append(str(r[1]))
    finally:
        conn.close()

    # Overlay fresh route JSON files on disk so max_ships / status / park / once are never stale.
    routes_dir = game_dir / "routes"
    if routes_dir.is_dir():
        for p in sorted(routes_dir.glob("*.json")):
            if p.name == "plan.json":
                continue
            try:
                obj = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(obj, dict):
                continue
            rid = str(obj.get("id") or p.stem)
            meta = dict(route_meta.get(rid) or {"id": rid})
            for k in ("kind", "status", "max_ships", "once", "park"):
                if k in obj:
                    meta[k] = obj[k]
            route_meta[rid] = meta

    # Load role plans from game/routes/plans/*.json, filling any missing roles from plan_routes.
    plans = {}
    plans_dir = game_dir / "routes" / "plans"
    if plans_dir.is_dir():
        for p in sorted(plans_dir.glob("*.json")):
            try:
                obj = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(obj, dict) and isinstance(obj.get("routes"), list):
                role = str(obj.get("role") or p.stem)
                plans[role] = [str(r) for r in obj["routes"] if isinstance(r, str) and r]
    for role, rids in db_plans.items():
        if role not in plans:
            plans[role] = rids

    # Merge route_earnings rows with route_meta.
    rows = []
    for er in earnings:
        rid = er.get("route")
        if not isinstance(rid, str) or not rid:
            continue
        merged = dict(route_meta.get(rid) or {})
        merged.update(er)
        merged["route"] = rid
        # Keep fresh max_ships / status / once / park from route_meta over anything else.
        meta = route_meta.get(rid) or {}
        for k in ("max_ships", "status", "once", "park"):
            if k in meta:
                merged[k] = meta[k]
        rows.append(merged)
    return rows, ships, plans, None


def _current_who():
    try:
        import division
        kind, name = division.member()
        if kind == "member" and name:
            return name
    except Exception:
        pass
    return DEFAULT_AUTHOR


def apply_cap(game_dir, data_dir, who, rid, ships, stamp):
    """Apply a route max_ships change strictly through fill.raise_cap."""
    import fill
    return fill.raise_cap(str(game_dir), str(data_dir), who, rid, int(ships), stamp)


def run_pass(root, data, apply_changes=True, log_decisions=True, now=None, who=None, raise_cap_fn=None):
    """Execute one governor pass (show or run). Returns (exit_code, lines, decisions)."""
    now_ts = _parse_ts(now) if now is not None else time.time()
    if now_ts is None:
        now_ts = time.time()
    game_dir, _repo_dir = resolve_roots(root)
    policy = load_policy(game_dir)
    mode = str(policy.get("mode") or "dry-run")
    ks = kill_switch_path(data)

    if apply_changes and ks.exists():
        msg = "GOVERNOR | OFF: kill switch %s exists; doing nothing" % ks
        return 0, [msg], []

    rows, ships, plans, err = load_live_state(game_dir, data)
    if err:
        return 1, ["GOVERNOR | %s" % err], []

    history = load_history(data)
    eff_policy = dict(policy)
    if not apply_changes:
        eff_policy["mode"] = "dry-run"
    decisions = decide(rows, ships, plans, eff_policy, history, now_ts)

    header = "GOVERNOR | mode=%s%s | window=%s | min_runs=%s | step=%s%% | budget=%s/h | grow>%s | shrink<%s" % (
        mode,
        " (KILL SWITCH ON)" if ks.exists() else "",
        policy.get("window", "12h"),
        policy.get("min_runs", 20),
        policy.get("step_pct", 10),
        policy.get("max_moves_per_hour", 40),
        policy.get("grow_if_vph_above", 500),
        policy.get("shrink_if_vph_below", 0),
    )
    lines = [header]
    if not decisions:
        lines.append("  no changes proposed")
        return 0, lines, []

    stamp_human = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now_ts))
    actor = who or _current_who()
    cap_fn = raise_cap_fn or apply_cap
    to_log = []
    ok_all = True

    for d in decisions:
        entry = dict(d)
        if d.get("flagged") or d["to"] == d["from"]:
            lines.append("  [BREAKER] %-32s (%-8s) %3d -> %3d | vph=%7.1f runs=%4d | %s"
                         % (d["route"][:32], d["role"][:8], d["from"], d["to"], d["vph"], d["runs"], d["reason"]))
        elif apply_changes and mode == "on":
            ok, msg = cap_fn(game_dir, data, actor, d["route"], d["to"], stamp_human)
            if ok:
                entry["applied"] = True
                lines.append("  [APPLIED] %-32s (%-8s) %3d -> %3d | vph=%7.1f runs=%4d | %s | %s"
                             % (d["route"][:32], d["role"][:8], d["from"], d["to"], d["vph"], d["runs"], d["reason"], msg))
            else:
                ok_all = False
                entry["applied"] = False
                entry["reason"] = "%s; apply_failed: %s" % (d["reason"], " ".join(str(msg).split())[:160])
                lines.append("  [FAILED]  %-32s (%-8s) %3d -> %3d | %s"
                             % (d["route"][:32], d["role"][:8], d["from"], d["to"], msg))
        else:
            lines.append("  [DRY-RUN] %-32s (%-8s) %3d -> %3d | vph=%7.1f runs=%4d | %s"
                         % (d["route"][:32], d["role"][:8], d["from"], d["to"], d["vph"], d["runs"], d["reason"]))
        to_log.append(entry)

    if log_decisions and to_log:
        append_history(data, to_log)
    return (0 if ok_all else 1), lines, to_log


# ---- Whitelisted operator knobs (list, get, set with git commit as Trinity)

def _git_call(repo_dir, *args):
    """Reuse fill.git when available, else run git directly."""
    try:
        import fill
        return fill.git(repo_dir, *args)
    except Exception:
        done = subprocess.run(
            ["git", "-C", str(repo_dir)] + list(args),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        return done.returncode, done.stdout


def _git_root_for(path, fallback_repo):
    cur = Path(path).resolve().parent
    for cand in (cur,) + tuple(cur.parents):
        if (cand / ".git").exists():
            return cand
    return Path(fallback_repo).resolve()


def _commit_policy_file(target_path, fallback_repo, message, who=DEFAULT_AUTHOR):
    """Stage and commit one policy JSON file by path as `who <who@suggi-workspace.dev>`."""
    repo_dir = _git_root_for(target_path, fallback_repo)
    rel_path = os.path.relpath(str(Path(target_path).resolve()), str(repo_dir))
    code, out = _git_call(repo_dir, "add", "--", rel_path)
    if code != 0:
        return False, "git add failed: %s" % out.strip()[-240:]
    code, out = _git_call(
        repo_dir,
        "-c", "user.name=" + who,
        "-c", "user.email=%s@suggi-workspace.dev" % who.lower(),
        "commit", "-q", "-m", message, "--", rel_path,
    )
    if code == 0:
        _c, rev = _git_call(repo_dir, "log", "-1", "--format=%h")
        return True, "committed %s as %s: %s" % (rev.strip() or "?", who, message[:110])
    _git_call(repo_dir, "reset", "-q", "--", rel_path)
    return False, "git commit failed: %s" % out.strip()[-240:]


def _knob_bounds_text(spec):
    if spec["kind"] == "enum":
        return "|".join(spec["choices"])
    return "%d..%d" % (spec["min"], spec["max"])


def _parse_knob_value(name, spec, raw):
    if spec["kind"] == "enum":
        val = str(raw).strip() if raw is not None else ""
        if val not in spec["choices"]:
            raise ValueError("REFUSED: %s must be one of %s (got %r)" % (name, "|".join(spec["choices"]), raw))
        return val
    if isinstance(raw, bool) or raw is None:
        raise ValueError("REFUSED: %s must be an integer in %d..%d" % (name, spec["min"], spec["max"]))
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, float):
        if not raw.is_integer():
            raise ValueError("REFUSED: %s must be an integer in %d..%d (got %r)" % (name, spec["min"], spec["max"], raw))
        val = int(raw)
    elif isinstance(raw, str):
        s = raw.strip()
        try:
            val = int(s)
        except ValueError:
            raise ValueError("REFUSED: %s must be an integer in %d..%d (got %r)" % (name, spec["min"], spec["max"], raw))
    else:
        raise ValueError("REFUSED: %s must be an integer in %d..%d" % (name, spec["min"], spec["max"]))
    if val < spec["min"] or val > spec["max"]:
        raise ValueError("REFUSED: %s value %d out of bounds (%d..%d)" % (name, val, spec["min"], spec["max"]))
    return val


def _knob_path(root, spec):
    game_dir, repo_dir = resolve_roots(root)
    return game_dir / spec["rel_game"], repo_dir


def knob_get(root, name):
    """Return (current_value_or_None, spec) for a whitelisted knob; raises ValueError if unknown."""
    if name not in KNOBS:
        raise ValueError("REFUSED: unknown knob `%s`; allowed: %s" % (name, ", ".join(KNOBS)))
    spec = KNOBS[name]
    path, _repo_dir = _knob_path(root, spec)
    if not path.is_file():
        return None, spec
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, spec
    if not isinstance(doc, dict):
        return None, spec
    return doc.get(spec["key"]), spec


def knob_values(root=None):
    """Return [(name, current_value_or_None, spec)] for every whitelisted knob."""
    out = []
    for name, spec in KNOBS.items():
        val, _s = knob_get(root, name)
        out.append((name, val, spec))
    return out


def format_knob_list(root=None):
    """Render all whitelisted knobs with current values, bounds, and file/key."""
    lines = ["KNOBS | %d whitelisted settings" % len(KNOBS)]
    for name, val, spec in knob_values(root):
        shown = "--" if val is None else str(val)
        lines.append("  %-28s = %-12s [%s]  (%s :: %s)" % (
            name, shown, _knob_bounds_text(spec), spec["file"], spec["key"]))
    lines.append("Note: per-route max_ships stays with the existing `fill` tool (action=lift, e.g. fill.py lift <route> <ships>).")
    return lines


def knob_set(root, name, value, commit_fn=None, who=DEFAULT_AUTHOR):
    """Validate and set one whitelisted knob, preserving other JSON keys, and commit as Trinity.

    Returns (ok, message, old_value, new_value). Raises ValueError on unknown name or out-of-bounds value.
    """
    if name not in KNOBS:
        raise ValueError("REFUSED: unknown knob `%s`; allowed: %s" % (name, ", ".join(KNOBS)))
    spec = KNOBS[name]
    parsed = _parse_knob_value(name, spec, value)
    path, repo_dir = _knob_path(root, spec)

    had_file = path.is_file()
    prev_bytes = None
    if had_file:
        prev_bytes = path.read_bytes()
        try:
            doc = json.loads(prev_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            return False, "REFUSED: %s is not valid JSON: %s" % (spec["file"], exc), None, parsed
        if not isinstance(doc, dict):
            return False, "REFUSED: %s is not a JSON object" % spec["file"], None, parsed
    elif spec["rel_game"] == "governor-policy.json":
        doc = default_policy()
    else:
        return False, "REFUSED: policy file not found: %s" % path, None, parsed

    old_val = doc.get(spec["key"])
    if had_file and type(old_val) is type(parsed) and old_val == parsed:
        return True, "unchanged: %s is already %s" % (name, parsed), old_val, parsed

    doc[spec["key"]] = parsed
    text = json.dumps(doc, indent=1, ensure_ascii=True) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path("%s.%d.tmp" % (path, os.getpid()))
    tmp.write_text(text, encoding="ascii")
    os.replace(tmp, path)

    msg = "knob: %s %s -> %s (%s)" % (name, old_val if old_val is not None else "unset", parsed, spec["file"])
    committer = commit_fn or _commit_policy_file
    ok, commit_msg = committer(path, repo_dir, msg, who)
    if not ok:
        if had_file and prev_bytes is not None:
            path.write_bytes(prev_bytes)
        elif not had_file and path.exists():
            path.unlink(missing_ok=True)
        return False, "REFUSED: %s (change rolled back)" % commit_msg, old_val, parsed
    return True, "%s: %s -> %s | %s" % (name, old_val if old_val is not None else "unset", parsed, commit_msg), old_val, parsed


# ---- CLI

def _parse_argv(argv):
    """Parse CLI args without confusing negative numeric values (e.g. -500) with flags."""
    opts = {"data": None, "root": None, "name": None, "value": None, "help": False}
    pos = []
    i = 0
    n = len(argv)
    while i < n:
        a = argv[i]
        if a in ("-h", "--help"):
            opts["help"] = True
            i += 1
        elif a in ("--data", "--root", "--name", "--value") and i + 1 < n:
            opts[a[2:]] = argv[i + 1]
            i += 2
        elif a.startswith("--data="):
            opts["data"] = a.split("=", 1)[1]
            i += 1
        elif a.startswith("--root="):
            opts["root"] = a.split("=", 1)[1]
            i += 1
        elif a.startswith("--name="):
            opts["name"] = a.split("=", 1)[1]
            i += 1
        elif a.startswith("--value="):
            opts["value"] = a.split("=", 1)[1]
            i += 1
        else:
            pos.append(a)
            i += 1
    return opts, pos


def _main_knob(root, opts, rest):
    action = rest[0] if rest else "list"
    if action == "list":
        print("\n".join(format_knob_list(root)))
        return 0
    if action == "get":
        name = opts["name"] if opts["name"] is not None else (rest[1] if len(rest) > 1 else "")
        if not name:
            print("REFUSED: knob get needs <name>")
            return 1
        try:
            val, spec = knob_get(root, name)
        except ValueError as exc:
            print(str(exc))
            return 1
        shown = "--" if val is None else str(val)
        print("%s = %s [%s] (%s :: %s)" % (name, shown, _knob_bounds_text(spec), spec["file"], spec["key"]))
        return 0
    if action == "set":
        name = opts["name"] if opts["name"] is not None else (rest[1] if len(rest) > 1 else "")
        raw_val = opts["value"]
        if raw_val is None:
            idx = 2 if opts["name"] is None else 1
            raw_val = rest[idx] if len(rest) > idx else None
        if not name or raw_val is None:
            print("REFUSED: knob set needs <name> <value>")
            return 1
        try:
            ok, msg, _old, _new = knob_set(root, name, raw_val)
        except ValueError as exc:
            print(str(exc))
            return 1
        print(msg)
        return 0 if ok else 1
    print("REFUSED: unknown knob action `%s` (use list, get, or set)" % action)
    return 1


def main(argv=None):
    opts, pos = _parse_argv(list(sys.argv[1:] if argv is None else argv))
    if opts["help"]:
        print(__doc__)
        return 0
    root = opts["root"] or str(Path(__file__).resolve().parent.parent)
    data = opts["data"] or default_data()
    verb = pos[0] if pos else "show"
    if verb == "knob":
        return _main_knob(root, opts, pos[1:])
    if verb == "show":
        code, lines, _decisions = run_pass(root, data, apply_changes=False, log_decisions=False)
        print("\n".join(lines))
        return code
    if verb == "run":
        code, lines, _decisions = run_pass(root, data, apply_changes=True, log_decisions=True)
        print("\n".join(lines))
        return code
    print(__doc__)
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
