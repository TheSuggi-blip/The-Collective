#!/usr/bin/env python3
"""scoreboard.py -- one-screen (<=50 lines) operator scoreboard for The Collective.

WHAT: builds a single-screen daily steering view from <data>/store/read.db,
      <data>/fleet/governor.jsonl, policy JSON files, and worker pool state files:
        (a) money: last 6 whole UTC hours (stats_money_hour, division 'Fleet') plus wallets and treasury now
        (b) per role: ship counts, ships.activity breakdown (job / travelling / idle / docked),
            and ship-weighted value per ship-hour (vph_12h, fallback cph_12h)
        (c) 5 best and 5 worst routes by vph_12h (fallback cph_12h) with ships and runs_12h
        (d) governor mode and last 10 decisions from <data>/fleet/governor.jsonl
        (e) current values of all whitelisted operator knobs
        (f) up to 5 computed red flags (low treasury < 120,000; role > 30% idle; route with ships
            and 0 runs in 2h; worker pool slowest world > 180s/load; tripped governor breakers)
      Used by both the MCP `scoreboard` tool and `hive.py scoreboard`.

RULES:
  - Strictly read-only: opens read.db immutable and never writes files or sends game commands.
  - Fits on one screen (at most ~50 lines).

Usage:
  scoreboard.py [--role ROLE] [--data DIR] [--root DIR]

Stdlib only. ASCII only.
"""

import json
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import governor  # noqa: E402

TREASURY_FLOOR_FLAG = 120000
IDLE_PCT_FLAG = 30.0
POOL_SLOW_SEC_FLAG = 180.0
STALLED_RUNS_WINDOW_S = 7200
MAX_FLAGS = 5


def _num(val):
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    return None


def _fmt_int(val):
    v = _num(val)
    return format(int(round(v)), ",") if v is not None else "--"


def _fmt_signed(val):
    v = _num(val)
    if v is None:
        return "--"
    n = int(round(v))
    return ("+%s" % format(n, ",")) if n >= 0 else format(n, ",")


def _age_text(seconds):
    s = max(0, int(seconds))
    if s < 120:
        return "%ds old" % s
    if s < 7200:
        return "%dm old" % (s // 60)
    return "%.1fh old" % (s / 3600.0)


def classify_activity(activity, in_transit=0, docked=0):
    """Classify ships.activity into 'job', 'travelling', 'idle', or 'docked'."""
    act = str(activity or "").strip().lower()
    if not act or act == "idle":
        return "idle"
    if act == "docked":
        return "docked"
    if act.startswith("order ") or act.startswith("loop "):
        return "job"
    if act.startswith("goal "):
        rest = act[5:]
        if any(k in rest for k in (
            "prepare-at-station", "navigate", "go-to", "travel",
            "dock-at", "jump", "transit", "return",
        )):
            return "travelling"
        return "job"
    if in_transit:
        return "travelling"
    return "job"


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def pool_slow_flags(data, threshold_s=POOL_SLOW_SEC_FLAG):
    """Scan host/state.json and host/pools/*/state.json for worlds taking > threshold_s per load.

    Each state file may contain `cache`: {world: [loads, seconds, stale]}.
    Returns list of (sec_per_load, pool_label, world, loads, total_seconds), slowest first.
    """
    host_dir = Path(data) / "fleet" / "host"
    targets = []
    main_state = host_dir / "state.json"
    if main_state.is_file():
        targets.append(("host", main_state))
    pools_dir = host_dir / "pools"
    if pools_dir.is_dir():
        for st in sorted(pools_dir.glob("*/state.json")):
            if st.is_file():
                targets.append((st.parent.name, st))

    slow = []
    for default_label, path in targets:
        doc = _read_json(path)
        if not isinstance(doc, dict):
            continue
        cache = doc.get("cache")
        if not isinstance(cache, dict):
            continue
        label = str(doc.get("pool") or default_label)
        worst = None
        for world, vals in cache.items():
            if not isinstance(vals, list) or len(vals) < 2:
                continue
            loads = _num(vals[0])
            secs = _num(vals[1])
            if loads is None or loads <= 0 or secs is None:
                continue
            per_load = secs / loads
            if worst is None or per_load > worst[0]:
                worst = (per_load, label, str(world), int(loads), secs)
        if worst is not None and worst[0] > float(threshold_s):
            slow.append(worst)
    slow.sort(key=lambda r: (-r[0], r[1], r[2]))
    return slow


def compute_red_flags(
    treasury,
    role_rows,
    on_route,
    runs_2h,
    slow_pools,
    recent_breakers=(),
    max_flags=MAX_FLAGS,
):
    """Compute prioritized red flags in code. Returns (shown_flags, total_count)."""
    flags = []
    if treasury is not None and treasury < TREASURY_FLOOR_FLAG:
        flags.append("LOW TREASURY: %s cr (< %s)" % (_fmt_int(treasury), _fmt_int(TREASURY_FLOOR_FLAG)))

    for per_load, label, world, loads, secs in slow_pools:
        flags.append("SLOW POOL %s: %s %.0fs/load (%d loads, %.0fs)" % (label, world, per_load, loads, secs))

    idle_alerts = []
    for r in role_rows:
        tot = r.get("ships") or 0
        idle = r.get("idle") or 0
        if tot > 0:
            pct = 100.0 * idle / tot
            if pct > IDLE_PCT_FLAG:
                idle_alerts.append((pct, r["role"], idle, tot))
    idle_alerts.sort(key=lambda x: (-x[0], x[1]))
    for pct, rname, idle, tot in idle_alerts:
        flags.append("IDLE ROLE %s: %d/%d (%.0f%% > %.0f%%)" % (rname, idle, tot, pct, IDLE_PCT_FLAG))

    stalled = []
    for rid, cnt in (on_route or {}).items():
        if cnt > 0 and (runs_2h or {}).get(rid, 0) == 0:
            stalled.append((cnt, rid))
    stalled.sort(key=lambda x: (-x[0], x[1]))
    for cnt, rid in stalled:
        flags.append("STALLED ROUTE %s: %d ships, 0 runs in 2h" % (rid, cnt))

    for rid, reason in recent_breakers:
        flags.append("BREAKER %s: %s" % (rid, str(reason)[:56]))

    return flags[:max_flags], len(flags)


def _query_dicts(conn, sql, params=()):
    cur = conn.execute(sql, params)
    cols = [d[0] for d in (cur.description or ())]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _load_db_snapshot(data, now_ts):
    """Read money, ships, route_earnings, plans, runs_2h, and treasury from read.db."""
    out = {
        "db_age": "missing",
        "money_hours": [],
        "wallets": None,
        "treasury": None,
        "ships": [],
        "earnings": [],
        "has_vph": False,
        "runs_2h": None,
        "plans": defaultdict(set),
    }
    db_path = Path(data) / "store" / "read.db"
    if db_path.is_file():
        try:
            out["db_age"] = _age_text(now_ts - db_path.stat().st_mtime)
        except OSError:
            out["db_age"] = "unreadable"

    conn = governor.open_ro_db(data)
    if conn is None:
        return out

    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}

        if "stats_money_hour" in tables:
            hour_floor = (int(now_ts) // 3600) * 3600
            sql_whole = (
                "SELECT hour, minutes, income, costs, fuel, net, wallets_end, treasury "
                "FROM stats_money_hour WHERE division = 'Fleet' AND hour < ? "
                "ORDER BY hour DESC LIMIT 6"
            )
            mrows = _query_dicts(conn, sql_whole, (hour_floor,))
            if not mrows:
                sql_any = (
                    "SELECT hour, minutes, income, costs, fuel, net, wallets_end, treasury "
                    "FROM stats_money_hour WHERE division = 'Fleet' "
                    "ORDER BY hour DESC LIMIT 6"
                )
                mrows = _query_dicts(conn, sql_any)
            mrows.reverse()
            out["money_hours"] = mrows

        if "ships" in tables:
            out["ships"] = _query_dicts(conn, "SELECT * FROM ships")
            w_vals = [_num(s.get("credits")) for s in out["ships"]]
            w_nums = [v for v in w_vals if v is not None]
            if w_nums:
                out["wallets"] = sum(w_nums)

        if "faction" in tables:
            frow = conn.execute("SELECT treasury FROM faction LIMIT 1").fetchone()
            if frow is not None and _num(frow[0]) is not None:
                out["treasury"] = _num(frow[0])

        if "route_earnings" in tables:
            erows = _query_dicts(conn, "SELECT * FROM route_earnings")
            out["earnings"] = erows
            out["has_vph"] = any(_num(r.get("vph_12h")) is not None for r in erows)

        if "plan_routes" in tables:
            for r in conn.execute("SELECT role, route FROM plan_routes").fetchall():
                if r[0] and r[1]:
                    out["plans"][str(r[0]).lower()].add(str(r[1]))

        if "runs" in tables:
            cutoff = int(now_ts) - STALLED_RUNS_WINDOW_S
            rcounts = {}
            for rid, cnt in conn.execute("SELECT route, COUNT(*) FROM runs WHERE t >= ? GROUP BY route", (cutoff,)).fetchall():
                if rid:
                    rcounts[str(rid)] = int(cnt or 0)
            out["runs_2h"] = rcounts
        elif "route_hour" in tables:
            hcut = (int(now_ts) // 3600 - 2) * 3600
            rcounts = {}
            for rid, cnt in conn.execute("SELECT route, SUM(runs) FROM route_hour WHERE hour >= ? GROUP BY route", (hcut,)).fetchall():
                if rid:
                    rcounts[str(rid)] = int(cnt or 0)
            out["runs_2h"] = rcounts
    finally:
        conn.close()

    # Fallbacks for wallets / treasury if tables lacked them.
    if out["wallets"] is None:
        if out["money_hours"] and _num(out["money_hours"][-1].get("wallets_end")) is not None:
            out["wallets"] = _num(out["money_hours"][-1]["wallets_end"])
        else:
            fl = _read_json(Path(data) / "fleet" / "fleet.json")
            if isinstance(fl, dict) and isinstance(fl.get("totals"), dict):
                out["wallets"] = _num(fl["totals"].get("credits"))
    if out["treasury"] is None:
        emp = _read_json(Path(data) / "empire" / "empire.json")
        if isinstance(emp, dict) and isinstance(emp.get("faction"), dict):
            out["treasury"] = _num(emp["faction"].get("treasury"))
        if out["treasury"] is None and out["money_hours"]:
            out["treasury"] = _num(out["money_hours"][-1].get("treasury"))

    return out


def _fmt_route_cell(item):
    if not item:
        return " " * 43
    return "%-22s %3ds %5dr %+8.0f" % (
        item["route"][:22], item["ships"], item["runs"], item["vph"])


def build_scoreboard(root, data, role=None, now=None):
    """Build the complete one-screen operator scoreboard text (<=50 lines)."""
    now_ts = governor._parse_ts(now) if now is not None else time.time()
    if now_ts is None:
        now_ts = time.time()
    game_dir, _repo_dir = governor.resolve_roots(root)
    role_filter = str(role).strip().lower() if role else None
    snap = _load_db_snapshot(data, now_ts)

    # Also load disk plan files if DB plan_routes was empty.
    plans = {r: set(s) for r, s in snap["plans"].items()}
    plans_dir = game_dir / "routes" / "plans"
    if plans_dir.is_dir():
        for p in sorted(plans_dir.glob("*.json")):
            obj = _read_json(p)
            if isinstance(obj, dict) and isinstance(obj.get("routes"), list):
                rname = str(obj.get("role") or p.stem).lower()
                plans.setdefault(rname, set()).update(str(x) for x in obj["routes"] if isinstance(x, str))

    metric_label = "vph_12h" if snap["has_vph"] else "cph_12h"
    route_vph = {}
    route_runs = {}
    for er in snap["earnings"]:
        rid = er.get("route")
        if not isinstance(rid, str) or not rid:
            continue
        val, _m = governor._row_vph(er, "12h")
        if val is not None:
            route_vph[rid] = val
        route_runs[rid] = governor._row_runs(er, "12h")

    # Fallback runs_2h from route_earnings if neither runs nor route_hour existed.
    runs_2h = snap["runs_2h"]
    if runs_2h is None:
        runs_2h = {}
        for er in snap["earnings"]:
            rid = er.get("route")
            hs = _num(er.get("hours_since"))
            r4 = governor._row_runs(er, "4h")
            if isinstance(rid, str) and rid and hs is not None and hs < 2 and r4 > 0:
                runs_2h[rid] = r4

    # Aggregate ships by role and by route.
    on_route_all = Counter()
    on_route_scoped = Counter()
    by_role = defaultdict(lambda: {"ships": 0, "job": 0, "trav": 0, "idle": 0, "docked": 0, "vph_sum": 0.0, "vph_n": 0})
    for ship in snap["ships"]:
        rname = str(ship.get("role") or "unknown").lower()
        rid = governor._ship_route(ship)
        if rid:
            on_route_all[rid] += 1
            if role_filter is None or rname == role_filter:
                on_route_scoped[rid] += 1
        bucket = classify_activity(ship.get("activity"), ship.get("in_transit"), ship.get("docked"))
        st = by_role[rname]
        st["ships"] += 1
        if bucket == "job":
            st["job"] += 1
        elif bucket == "travelling":
            st["trav"] += 1
        elif bucket == "idle":
            st["idle"] += 1
        if ship.get("docked") or bucket == "docked":
            st["docked"] += 1
        if rid and rid in route_vph:
            st["vph_sum"] += route_vph[rid]
            st["vph_n"] += 1

    all_role_rows = []
    for rname in sorted(by_role):
        st = by_role[rname]
        w_vph = (st["vph_sum"] / st["vph_n"]) if st["vph_n"] > 0 else None
        all_role_rows.append({
            "role": rname,
            "ships": st["ships"],
            "job": st["job"],
            "trav": st["trav"],
            "idle": st["idle"],
            "docked": st["docked"],
            "w_vph": w_vph,
        })
    shown_role_rows = [r for r in all_role_rows if role_filter is None or r["role"] == role_filter]

    # Header
    stamp_hdr = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now_ts))
    scope_txt = ("role=" + role_filter) if role_filter else "all"
    lines = ["SCOREBOARD | %s | %s | read.db %s" % (stamp_hdr, scope_txt, snap["db_age"])]

    # (a) Money
    wallets, treasury = snap["wallets"], snap["treasury"]
    total_cr = (wallets + treasury) if (wallets is not None and treasury is not None) else None
    lines.append("MONEY | wallets %s + treasury %s = %s cr | last 6 whole UTC h (Fleet):"
                 % (_fmt_int(wallets), _fmt_int(treasury), _fmt_int(total_cr)))
    if snap["money_hours"]:
        for mr in snap["money_hours"][-6:]:
            hr = _num(mr.get("hour"))
            htxt = time.strftime("%H:00", time.gmtime(hr)) if hr is not None else "??:??"
            lines.append("  %s  inc %10s  cost %10s  fuel %9s  net %10s" % (
                htxt,
                _fmt_int(mr.get("income")),
                _fmt_int(mr.get("costs")),
                _fmt_int(mr.get("fuel")),
                _fmt_signed(mr.get("net")),
            ))
    else:
        lines.append("  no stats_money_hour rows for division Fleet")

    # (b) Per role
    lines.append("ROLES | activity (job/trav/idle), docked, ship-weighted %s:" % metric_label)
    if shown_role_rows:
        for r in shown_role_rows[:8]:
            idle_pct = (100.0 * r["idle"] / r["ships"]) if r["ships"] else 0.0
            lines.append("  %-10s %3ds  job=%3d trav=%3d idle=%3d (%2.0f%%) dock=%3d  %s=%8s" % (
                r["role"][:10], r["ships"], r["job"], r["trav"], r["idle"], idle_pct,
                r["docked"], metric_label, _fmt_signed(r["w_vph"]),
            ))
    else:
        lines.append("  no ships read%s" % (" for role " + role_filter if role_filter else ""))

    # (c) 5 best and 5 worst routes by vph_12h (fallback cph_12h)
    allowed_routes = None
    if role_filter is not None:
        allowed_routes = set(plans.get(role_filter) or ()) | set(on_route_scoped.keys())
    scored = []
    for rid, vph in route_vph.items():
        if allowed_routes is not None and rid not in allowed_routes:
            continue
        runs_n = route_runs.get(rid, 0)
        scored.append({"route": rid, "vph": vph, "runs": runs_n, "ships": on_route_all.get(rid, 0)})
    with_runs = [x for x in scored if x["runs"] > 0]
    pool_routes = with_runs if with_runs else scored
    best5 = sorted(pool_routes, key=lambda x: (-x["vph"], -x["runs"], x["route"]))[:5]
    worst5 = sorted(pool_routes, key=lambda x: (x["vph"], -x["runs"], x["route"]))[:5]
    left_hdr = ("ROUTES (%s; s=ships, r=runs_12h) BEST 5" % metric_label).ljust(45)
    lines.append("%s | WORST 5" % left_hdr)
    if best5 or worst5:
        for idx in range(max(len(best5), len(worst5))):
            left = _fmt_route_cell(best5[idx] if idx < len(best5) else None)
            right = _fmt_route_cell(worst5[idx] if idx < len(worst5) else None)
            lines.append("  %s | %s" % (left, right))
    else:
        lines.append("  no measured routes in route_earnings")

    # (d) Governor mode and last 10 decisions
    policy = governor.load_policy(game_dir)
    gov_mode = str(policy.get("mode") or "dry-run")
    ks_tag = " [OFF: governor.off]" if governor.kill_switch_path(data).exists() else ""
    hist = governor.load_history(data)
    scoped_hist = [h for h in hist if role_filter is None or str(h.get("role") or "").lower() == role_filter]
    last10 = scoped_hist[-10:]
    if last10:
        lines.append("GOVERNOR | mode=%s%s | last %d decisions:" % (gov_mode, ks_tag, len(last10)))
        for h in last10:
            ts_val = governor._parse_ts(h.get("time"))
            t_short = time.strftime("%m-%d %H:%M", time.gmtime(ts_val)) if ts_val is not None else str(h.get("time") or "")[:11]
            if h.get("flagged"):
                tag = "BRK"
            elif h.get("applied") is False:
                tag = "ERR"
            elif h.get("mode") == "on":
                tag = "on "
            else:
                tag = "dry"
            vph_s = _fmt_signed(h.get("vph"))
            runs_s = str(h.get("runs") if h.get("runs") is not None else "-")
            reason_s = str(h.get("reason") or "")[:28]
            lines.append("  %s [%s] %-22s (%-7s) %3s->%-3s %7s r=%-4s %s" % (
                t_short, tag, str(h.get("route") or "?")[:22], str(h.get("role") or "?")[:7],
                h.get("from", "?"), h.get("to", "?"), vph_s, runs_s, reason_s,
            ))
    else:
        lines.append("GOVERNOR | mode=%s%s | no decisions in governor.jsonl" % (gov_mode, ks_tag))

    # (e) Knobs (12 whitelisted knobs, packed 3 per line = 5 lines total)
    kvals = governor.knob_values(game_dir)
    lines.append("KNOBS (use knob tool; route max_ships -> fill lift):")
    for idx in range(0, len(kvals), 3):
        chunk = kvals[idx:idx + 3]
        lines.append("  " + " | ".join("%s=%s" % (n, "--" if v is None else v) for n, v, _s in chunk))

    # (f) Up to 5 red flags computed in code
    slow_pools = pool_slow_flags(data)
    br_hours = float((policy.get("breaker") or {}).get("hours", 6)) if isinstance(policy.get("breaker"), dict) else 6.0
    recent_breakers = []
    seen_br = set()
    for h in reversed(hist):
        if not h.get("flagged"):
            continue
        rid = str(h.get("route") or "")
        ts = governor._parse_ts(h.get("time"))
        if rid and rid not in seen_br and (ts is None or (0.0 <= now_ts - ts <= br_hours * 3600.0)):
            seen_br.add(rid)
            recent_breakers.append((rid, h.get("reason") or "breaker tripped"))
    flag_roles = shown_role_rows if role_filter else all_role_rows
    flag_routes = on_route_scoped if role_filter else on_route_all
    flags, total_flags = compute_red_flags(
        treasury, flag_roles, flag_routes, runs_2h, slow_pools, recent_breakers, max_flags=MAX_FLAGS)
    if flags:
        more = (" of %d" % total_flags) if total_flags > len(flags) else ""
        lines.append("RED FLAGS (%d%s):" % (len(flags), more))
        for fl in flags:
            lines.append("  ! %s" % fl)
    else:
        lines.append("RED FLAGS | none")

    return "\n".join(lines)


def _parse_argv(argv):
    opts = {"role": None, "data": None, "root": None, "help": False}
    pos = []
    i = 0
    n = len(argv)
    while i < n:
        a = argv[i]
        if a in ("-h", "--help"):
            opts["help"] = True
            i += 1
        elif a in ("--role", "--data", "--root") and i + 1 < n:
            opts[a[2:]] = argv[i + 1]
            i += 2
        elif a.startswith("--role="):
            opts["role"] = a.split("=", 1)[1]
            i += 1
        elif a.startswith("--data="):
            opts["data"] = a.split("=", 1)[1]
            i += 1
        elif a.startswith("--root="):
            opts["root"] = a.split("=", 1)[1]
            i += 1
        else:
            pos.append(a)
            i += 1
    return opts, pos


def main(argv=None):
    opts, pos = _parse_argv(list(sys.argv[1:] if argv is None else argv))
    if opts["help"]:
        print(__doc__)
        return 0
    root = opts["root"] or str(Path(__file__).resolve().parent.parent)
    data = opts["data"] or governor.default_data()
    role = opts["role"] or (pos[0] if pos else None)
    print(build_scoreboard(root, data, role=role))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
