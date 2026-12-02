"""Executive Control Tower CLI backing the Collective MCP `network`, `kpis`, and `accounting` tools.

Read-only analytics over read.db (station_telemetry, ranch_status, cltv_open_orders, cltv_sell_orders,
station_revenue_log, faction_facilities, faction_storage, passenger_boards, places), kpi_snapshot.json,
accounting.py, and station_pnl.py. Stdlib only. Pure 7-bit ASCII.

Usage:
  network_ctrl.py network [--no-rivals] [--data <dir>]
  network_ctrl.py kpis [--window 1h|6h|24h] [--wing <id>] [--goals-only] [--data <dir>]
  network_ctrl.py accounting [--window 1h|6h|24h] [--no-bs] [--data <dir>]
"""

import json
import os
import sqlite3
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve()
REPO_DEFAULT = str(HERE.parents[2])
DATA_DEFAULT = "/srv/collective/data"
sys.path.insert(0, str(HERE.parent))

import accounting as _acc
import kpi_engine as _kpi
import station_pnl as _spnl


def _ro_db(data_dir):
    p = Path(data_dir) / "store" / "read.db"
    if not p.is_file():
        return None
    return sqlite3.connect("file:%s?mode=ro" % p, uri=True, timeout=5.0)


def _tables(conn):
    if conn is None:
        return set()
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}


def _read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return default


def _fmt(n):
    if n is None:
        return "--"
    try:
        return format(int(round(float(n))), ",")
    except (TypeError, ValueError):
        return str(n)


def _signed(n):
    if n is None:
        return "--"
    v = int(round(float(n)))
    return ("%+d" % v) if abs(v) < 1000 else (("%+s" % format(v, ",")))


def cmd_network(data_dir=DATA_DEFAULT, repo_root=REPO_DEFAULT, include_rivals=True):
    """5-Station 1 cr/u Super-Monopoly Control Tower report."""
    now = time.time()
    conn = _ro_db(data_dir)
    tbls = _tables(conn)
    lines = ["=== COLLECTIVE 5-STATION 1 CR/U MONOPOLY CONTROL TOWER ==="]

    # 1. Owned stations & outposts telemetry
    own_rows = []
    riv_rows = []
    if conn is not None and "station_telemetry" in tbls:
        cols = ("base, name, system, tag, is_own, kind, public_access, refuel_price_each, "
                "repair_price_per_hull, market_fee_bps, fuel, max_fuel, hull, max_hull, "
                "shield, max_shield, condition, satisfaction_pct, satisfied_count, total_service_infra, "
                "power_draw, power_supply, life_demand, life_supply, dining_points, leisure_points, "
                "appeal, tourism_revenue, services, gate_json, t")
        for r in conn.execute("SELECT %s FROM station_telemetry ORDER BY is_own DESC, tourism_revenue DESC, name ASC" % cols).fetchall():
            rec = dict(zip([c.strip() for c in cols.split(",")], r))
            if rec["is_own"]:
                own_rows.append(rec)
            else:
                riv_rows.append(rec)

    # A wrecked base of ours gives no service: station_telemetry.condition is the service-upkeep condition and reads
    # 'thriving' through a wreck, so the wreck comes from the public station list (view our_stations), with what the
    # store knows of the repair (damaged facilities, repair goods held). The repair bill itself is read by get_base only.
    wrecked = {}
    if conn is not None:
        try:
            for w_base, w_name, w_sys in conn.execute(
                "SELECT base, name, system FROM our_stations WHERE COALESCE(wrecked, 0) = 1 AND base IS NOT NULL"
            ).fetchall():
                wrecked[str(w_base)] = {"name": w_name, "system": w_sys, "lacks": []}
        except sqlite3.Error:
            wrecked = {}
        for w_base, w_rec in wrecked.items():
            try:
                if "faction_facilities" in tbls:
                    dmg = [str(n or t) for n, t in conn.execute(
                        "SELECT name, type FROM faction_facilities WHERE base = ? AND COALESCE(damaged, 0) = 1", (w_base,)).fetchall()]
                    if dmg:
                        w_rec["lacks"].append("damaged: " + ", ".join(dmg))
                if "faction_storage" in tbls:
                    held = dict(conn.execute(
                        "SELECT item, units FROM faction_storage WHERE base = ? AND item IN ('steel_plate', 'circuit_board')", (w_base,)).fetchall())
                    w_rec["lacks"].append("holds steel_plate %s, circuit_board %s" % (_fmt(held.get("steel_plate") or 0), _fmt(held.get("circuit_board") or 0)))
            except sqlite3.Error:
                pass
            w_rec["lacks"].append("repair bill not in store")

    # Facility health flags (power_throttled, damaged, under_construction, arrears)
    fac_alerts = []
    if conn is not None and "faction_facilities" in tbls:
        fcols = {c[1] for c in conn.execute("PRAGMA table_info(faction_facilities)").fetchall()}
        if "power_throttled" in fcols:
            for r in conn.execute(
                "SELECT base, name, type, damaged, power_throttled, under_construction, arrears_owed, ticks_until_complete "
                "FROM faction_facilities WHERE damaged=1 OR power_throttled=1 OR under_construction=1 OR COALESCE(arrears_owed,0)>0"
            ).fetchall():
                fac_alerts.append(r)

    # Venue stocking summary from station_pnl
    pnl_by_base = {}
    try:
        sp = _spnl.compute_station_pnl(data_dir=data_dir)
        for st in (sp.get("stations") or []):
            pnl_by_base[str(st.get("base") or "")] = st
    except Exception:
        sp = {}

    lines.append("\n1. OWNED STATIONS & OUTPOSTS LIVE TELEMETRY (%d bases%s)" % (len(own_rows), (", %d WRECKED" % len(wrecked)) if wrecked else ""))
    if not own_rows:
        lines.append("  (No station_telemetry rows yet -- run `empire.py telemetry` and let store refresh)")
    for w_base, w_rec in wrecked.items():
        lines.append("  WRECKED: %s @ %s -- no services, no fuel until repaired (%s)" % (
            w_rec["name"] or w_base, w_rec["system"] or "?", "; ".join(w_rec["lacks"])))
    for r in own_rows:
        bid = r["base"]
        if bid in wrecked:
            r = dict(r, condition="WRECKED")
        age_m = max(0, int((now - (r["t"] or now)) / 60))
        sp_s = pnl_by_base.get(bid) or {}
        venues = sp_s.get("venues") or []
        v_stock = sum(1 for v in venues if v.get("stocked"))
        v_tot = len(venues)
        ref_s = ("%d cr/u" % r["refuel_price_each"]) if r["refuel_price_each"] is not None else "n/a"
        fee_s = ("%.1f%%" % (r["market_fee_bps"] / 100.0)) if r["market_fee_bps"] is not None else "1.0%(def)"
        sat_s = ("%d%% (%s/%s)" % (r["satisfaction_pct"], r["satisfied_count"], r["total_service_infra"])) if r["satisfaction_pct"] is not None else "--"
        fuel_s = ("%s/%s" % (_fmt(r["fuel"]), _fmt(r["max_fuel"]))) if r["max_fuel"] else "--"
        pwr_s = ("%s/%s" % (r["power_draw"], r["power_supply"])) if r["power_supply"] is not None else "--"
        ls_s = ("%s/%s" % (r["life_demand"], r["life_supply"])) if r["life_supply"] is not None else "--"
        app_s = ("%d/%d (venues %d/%d)" % (r["appeal"] or 0, sp_s.get("built_appeal") or (r["appeal"] or 0), v_stock, v_tot)) if v_tot else str(r["appeal"] or 0)
        lines.append("  %-30s [%s | %s] fuel=%s tax=%s | cond=%s sat=%s | tank=%s | pwr=%s ls=%s | app=%s | tour=%s (%dm ago)" % (
            r["name"] or bid, r["kind"] or "?", r["system"] or "?", ref_s, fee_s,
            r["condition"] or "?", sat_s, fuel_s, pwr_s, ls_s, app_s, _fmt(r["tourism_revenue"]), age_m,
        ))
    if fac_alerts:
        lines.append("  FACILITY ALERTS (%d):" % len(fac_alerts))
        for b, nm, ft, dmg, pwr, uc, arr, tuc in fac_alerts[:12]:
            flags = [k for k, v in (("DAMAGED", dmg), ("POWER_THROTTLED", pwr), ("BUILDING(%st)" % tuc, uc), ("ARREARS=%s" % arr, arr)) if v]
            lines.append("    %s @ %s: %s" % (nm or ft, b, ", ".join(flags)))
    else:
        lines.append("  Facility health: 0 damaged, 0 power-throttled, 0 arrears")

    # 2. 1 cr/u Fuel Monopoly Value Chain & Launch Gate
    lines.append("\n2. 1 CR/U FUEL MONOPOLY ENGINE & LAUNCH GATE")
    kpi_snap = _read_json(Path(data_dir) / "fleet" / "kpi_snapshot.json", {})
    w24 = ((kpi_snap.get("windows") or {}).get("24h") or {})
    fl24 = w24.get("fleet") or {}
    infra = kpi_snap.get("infra") or {}
    feed_h = float(fl24.get("fuel_feedstock_h") or 0.0)
    fuel_eq_h = feed_h * 10.0
    paid_f = float(fl24.get("paid_fuel_h") or 0.0)
    unit_cr = round(paid_f / fuel_eq_h, 2) if fuel_eq_h >= 100.0 else None
    bnk_pct = float(fl24.get("bunker_avg_pct") or infra.get("bunker_avg_pct") or 0.0)
    dry_n = int(fl24.get("stranded_zero_fuel") or 0)
    own_st_prices = [r["refuel_price_each"] for r in own_rows if r["kind"] == "station" and r["refuel_price_each"] is not None]
    min_pub = min(own_st_prices) if own_st_prices else None
    has_peroxide = False
    if conn is not None and "faction_facilities" in tbls:
        p_cnt = conn.execute("SELECT COUNT(*) FROM faction_facilities WHERE type LIKE '%peroxide%' OR type LIKE '%fuel_synthesis%'").fetchone()[0]
        has_peroxide = bool(p_cnt)
    lines.append("  Public Refuel Price: %s (Target: 1 cr/u) | Internal Cost: %s cr/u | Feedstock: %s fuel-eq/h" % (
        ("%d cr/u" % min_pub) if min_pub is not None else "unknown",
        ("%.2f" % unit_cr) if unit_cr is not None else "--",
        _fmt(fuel_eq_h),
    ))
    lines.append("  Outpost Bunkers: %.1f%% avg fill | Stranded 0-fuel ships: %d | On-site Peroxide Synth: %s" % (
        bnk_pct, dry_n, "YES" if has_peroxide else "NO (keep pub >=4 cr/u until live to block tanker arb)",
    ))

    # 3. Passive Station Utility Economics (minimizing passive costs!) + Unique External Customers
    lines.append("\n3. PASSIVE STATION UTILITY ECONOMICS & EXTERNAL TRAFFIC")
    fj = _read_json(Path(data_dir) / "fleet" / "fleet.json", {})
    for h in (1, 6, 24):
        try:
            aw = _acc.compute_pnl(conn, repo_root=repo_root, data_dir=data_dir, fleet_json=fj, hours=h, now=now)
            so = aw.get("station_ops") or {}
            rev = int(so.get("station_revenue_h") or 0)
            tour = int(so.get("tourism_revenue_h") or 0)
            ref = int(so.get("refuel_revenue_h") or 0)
            tax = int(so.get("tax_rent_revenue_h") or 0)
            lab = int(so.get("station_labor_opex_h") or 0)
            cons = int(so.get("station_consumables_h") or 0)
            cons_full = int(so.get("station_consumables_full_h") or 0)
            net_m = rev + lab + cons
            lines.append("  %2dh: Gross=%s/h (Tour %s | Ref %s | Tax/Rent %s) | Labor=%s/h | LiveCons=%s/h (Full %s/h) -> NetMargin=%s/h" % (
                h, _signed(rev), _fmt(tour), _fmt(ref), _fmt(tax), _signed(lab), _signed(cons), _signed(cons_full), _signed(net_m),
            ))
        except Exception as exc:
            lines.append("  %2dh: accounting err (%s)" % (h, exc))

    if conn is not None and "station_revenue_log" in tbls:
        for lbl, sec in (("24h", 86400), ("7d", 7 * 86400)):
            cut = int(now - sec)
            row_u = conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT CASE WHEN payer!='' THEN payer END), COUNT(DISTINCT CASE WHEN citizen!='' THEN citizen END), COALESCE(SUM(amount),0) "
                "FROM station_revenue_log WHERE t >= ?", (cut,),
            ).fetchone()
            lines.append("  External Traffic (%3s): %d payouts | %d unique payers | %d unique tourists | +%s cr total" % (
                lbl, int(row_u[0] or 0), int(row_u[1] or 0), int(row_u[2] or 0), _fmt(row_u[3] or 0),
            ))

    # 4. Ranches, Jumpgates & Active Wormholes
    lines.append("\n4. WILDLIFE RANCHES, JUMPGATES & CHARTED WORMHOLES")
    ranch_rows = []
    if conn is not None and "ranch_status" in tbls:
        ranch_rows = conn.execute(
            "SELECT base_name, species_name, herd, capacity, fed_fraction, supplies_ok, cull_target, domestication_active FROM ranch_status"
        ).fetchall()
    if ranch_rows:
        for bn, spn, hd, cap, ff, sok, ct, dom in ranch_rows:
            lines.append("  Ranch @ %s (%s): herd %s/%s | fed %.0f%% | supplies=%s | cull=%s | dom=%s" % (
                bn, spn, hd, cap, 100.0 * float(ff or 0), "OK" if sok else "LOW", ct, "ON" if dom else "OFF",
            ))
    else:
        lines.append("  Ranches: 0 active (ranch_status auto-populates once deployed on Atria/Felis/outposts)")

    gate_rows = [r for r in own_rows if r.get("gate_json")]
    if gate_rows:
        for gr in gate_rows:
            gd = json.loads(gr["gate_json"])
            lines.append("  Gate @ %s -> %s: built=%s online=%s toll=%s cr upkeep_cycles=%s" % (
                gr["system"], gd.get("far_system_name") or gd.get("far_system_id"),
                gd.get("built"), gd.get("online"), gd.get("toll"), gd.get("upkeep_cycles_covered"),
            ))
    else:
        lines.append("  Jumpgates: 0 built (station_telemetry.gate_json auto-tracks phases/tolls/entangler upkeep)")

    wh_cnt = 0
    if conn is not None and "places" in tbls:
        wh_cnt = conn.execute("SELECT COUNT(*) FROM places WHERE kind='wormhole' OR poi LIKE 'wh\\_entrance\\_%' ESCAPE '\\' OR poi LIKE 'wh\\_exit\\_%' ESCAPE '\\'").fetchone()[0]
    lines.append("  Charted Wormholes in read.db: %d" % int(wh_cnt or 0))

    # 5. Competitor Station Pricing & Tourism Benchmark
    if include_rivals:
        lines.append("\n5. COMPETITOR STATION BENCHMARK (LIVE ZERO-TICK TELEMETRY: %d RIVAL STATIONS)" % len(riv_rows))
        if riv_rows:
            f_prices = [r["refuel_price_each"] for r in riv_rows if r["refuel_price_each"] is not None]
            if f_prices:
                lines.append("  Rival Refuel Prices: min=%d cr/u | median=%d cr/u | max=%d cr/u | 1 cr/u rivals=%d" % (
                    min(f_prices), sorted(f_prices)[len(f_prices) // 2], max(f_prices), sum(1 for p in f_prices if p <= 1),
                ))
            for r in riv_rows[:18]:
                ref_s = ("%2d cr/u" % r["refuel_price_each"]) if r["refuel_price_each"] is not None else "  --  "
                fee_s = ("%.1f%%" % (r["market_fee_bps"] / 100.0)) if r["market_fee_bps"] is not None else "1.0%"
                sat_s = ("%3d%%" % r["satisfaction_pct"]) if r["satisfaction_pct"] is not None else " -- "
                lines.append("  [%-4s] %-26s @ %-14s | fuel=%s tax=%s | cond=%-11s %s | app=%2d | tour=%11s" % (
                    r["tag"] or "?", (r["name"] or r["base"])[:26], (r["system"] or "?")[:14],
                    ref_s, fee_s, (r["condition"] or "?")[:11], sat_s, r["appeal"] or 0, _fmt(r["tourism_revenue"]),
                ))
        else:
            lines.append("  (No rival telemetry cached yet)")

    if conn is not None:
        conn.close()
    return "\n".join(lines)


def cmd_kpis(data_dir=DATA_DEFAULT, repo_root=REPO_DEFAULT, window="24h", wing="", goals_only=False):
    """1-call Executive KPI Scoreboard (15 Eternal Standing Goals + 17 Wing Scorecards)."""
    snap = _read_json(Path(data_dir) / "fleet" / "kpi_snapshot.json", {})
    if not snap or (time.time() - float(snap.get("at") or 0)) > 600:
        snap = _kpi.compute_fleet_kpis(repo_root=repo_root, data_dir=data_dir, write_signals=False)
    win_k = window if window in ("1h", "6h", "24h") else "24h"
    wdata = (snap.get("windows") or {}).get(win_k) or {}
    fl = wdata.get("fleet") or {}
    age_s = max(0, int(time.time() - float(snap.get("at") or time.time())))
    lines = ["=== COLLECTIVE KPI SCOREBOARD (%s window | snapshot %ds ago) ===" % (win_k, age_s)]
    lines.append("Fleet: EBIT=%s/h | Margin=%s%% | ROF=%sx | Working=%s/%s (Idle %.1f%%) | Freshness=%.1fm med (%.0f%% <=20m, %.0f%% <=10m)" % (
        _signed(fl.get("core_ebit_h")), fl.get("core_margin_pct"), fl.get("rev_per_fuel"),
        fl.get("working_ships"), fl.get("total_ships"), float(fl.get("idle_pct") or 0.0),
        float(fl.get("galaxy_median_min") or 0.0), float(fl.get("fresh_20m_pct") or 0.0), float(fl.get("fresh_10m_pct") or 0.0),
    ))
    goals = snap.get("standing_goals") or []
    lines.append("\n15 ETERNAL STANDING GOALS:")
    for g in goals:
        br = " [HWM!]" if g.get("breakout") else ""
        lines.append("  %-15s | %-10s (%5.1f) | %-24s | tgt=%-20s | %s%s" % (
            g.get("id"), g.get("status"), float(g.get("score") or g.get("pct") or 0.0),
            str(g.get("value") or "")[:24], str(g.get("target") or "")[:20], str(g.get("sub") or "")[:65], br,
        ))
    if not goals_only:
        wings = wdata.get("wings") or []
        if wing:
            wf = wing.strip().upper()
            wings = [w for w in wings if str(w.get("id") or "").upper() == wf or wf in str(w.get("name") or "").upper()]
        lines.append("\nWING SCORECARDS (%d shown):" % len(wings))
        for w in wings:
            ktxt = " | ".join("%s: %s (%s)" % (k.get("k"), k.get("v"), k.get("sub")) for k in (w.get("kpis") or []))
            lines.append("  %-6s %-26s | %-10s %5.1f | %s" % (
                w.get("id"), str(w.get("name") or "")[:26], w.get("status"), float(w.get("health_pct") or 0.0), ktxt,
            ))
    return "\n".join(lines)


def cmd_accounting(data_dir=DATA_DEFAULT, repo_root=REPO_DEFAULT, window="24h", include_bs=True):
    """1-call Reconciled GAAP/IFRS Financial Statements + Forensic Anomaly Guard."""
    hours = {"1h": 1, "6h": 6, "24h": 24}.get(window, 24)
    conn = _ro_db(data_dir)
    tbls = _tables(conn)
    fj = _read_json(Path(data_dir) / "fleet" / "fleet.json", {})
    aw = _acc.compute_pnl(conn, repo_root=repo_root, data_dir=data_dir, fleet_json=fj, hours=hours)
    rb = aw.get("revenue_breakdown") or {}
    ob = aw.get("opex_breakdown") or {}
    so = aw.get("station_ops") or {}

    lines = ["=== RECONCILED GAAP/IFRS INCOME STATEMENT (%dh window | source=%s) ===" % (hours, aw.get("cash_source"))]
    tot_rev = int(aw.get("raw_income_h") or 0) + int(aw.get("passive_inflows_h") or 0) + int(so.get("station_revenue_h") or 0)
    lines.append("REVENUE (Total Realized = %s/h):" % _signed(tot_rev))
    for lbl, val in (
        ("Bursars & Refining (4C/5A/5B)", rb.get("bursar_active_h")),
        ("Bursars Passive Limit/Escrow", rb.get("passive_escrow_h")),
        ("Mobile Trade (4A/4B)", rb.get("mobile_trade_h")),
        ("Core Logistics (6A/6C)", rb.get("logistics_core_h")),
        ("Passenger Liners (6B)", rb.get("passenger_liners_h")),
        ("Military & Hunters (1A-2B)", rb.get("military_h")),
        ("Mining & Intel Residual", int(rb.get("mining_h") or 0) + int(rb.get("intel_h") or 0)),
        ("Owned Stations -- Tourism", so.get("tourism_revenue_h")),
        ("Owned Stations -- Refuel/Repair", so.get("refuel_revenue_h")),
        ("Owned Stations -- Tax/Rent/Tolls", so.get("tax_rent_revenue_h")),
    ):
        lines.append("  %-34s %10s/h" % (lbl, _signed(val)))

    lines.append("\nMATCHED OPEX & STATION UPKEEP:")
    lines.append("  Fuel Burn (Paid): %s/h | Repairs: %s/h | Craft Inputs: %s/h | Other COGS: %s/h | Reclass Once: %s/h" % (
        _signed(-int(ob.get("fuel_h") or 0)), _signed(-int(ob.get("repair_h") or 0)),
        _signed(-int(ob.get("craft_inputs_h") or 0)), _signed(-int(ob.get("other_cogs_h") or 0)),
        _signed(ob.get("reclassified_once_h")),
    ))
    lines.append("  NPC Rent (%d fac): %s/h | Own Station Labor: %s/h | Other Treasury Ops Net: %s/h" % (
        int(so.get("npc_leased_count") or 0), _signed(so.get("npc_rent_h")),
        _signed(so.get("station_labor_opex_h")), _signed(so.get("treasury_other_h")),
    ))
    ebit = int(aw.get("recurring_cash_h") or 0) + int(so.get("treasury_ops_h") or 0)
    lines.append("  CORE EBIT (Ex-Seeds): %s/h | Seed Net: %s/h | CapEx Net: %s/h | Net Purse: %s/h" % (
        _signed(ebit), _signed(aw.get("seed_net_h")), _signed(aw.get("capex_net_h")), _signed(aw.get("purse_h")),
    ))
    lines.append("  MEMO: Live Stocked Station Consumables=%s/h (Full 100%% Cap=%s/h) | Unsold Inv Accrual=%s/h" % (
        _signed(so.get("station_consumables_h")), _signed(so.get("station_consumables_full_h")), _signed(aw.get("inventory_accrual_h")),
    ))

    # Forensic Anomaly Guard
    lines.append("\nFORENSIC ACCOUNTING GUARD:")
    w_fj = ((fj.get("totals") or {}).get("rates") or {}).get("windows", {}).get(window, {})
    unexp = int(w_fj.get("unexplained_per_hour") or 0)
    tr_oth = int(so.get("treasury_other_h") or 0)
    bad_lock = (Path(data_dir) / "fleet" / "onetime.lock").exists()
    ot_span = aw.get("onetime_span_hours")
    alerts = []
    if bad_lock:
        alerts.append("WARN: stale onetime.lock present (check retiring worker)")
    if tr_oth > 15000 and unexp < -15000:
        alerts.append("WARN: mirror-image unbooked deposits suspected (treasury_other=%s/h vs fleet_unexp=%s/h -- rolling out if fix just deployed)" % (_signed(tr_oth), _signed(unexp)))
    if ot_span is not None and ot_span < hours * 0.9:
        alerts.append("WARN: onetime.json span %.1fh < %dh window" % (ot_span, hours))
    lines.append("  Status: %s | onetime_span=%sh | fleet_unexp=%s/h | escrow_flow=%s/h" % (
        "; ".join(alerts) if alerts else "CLEAN",
        ("%.1f" % ot_span) if ot_span is not None else "?", _signed(unexp), _signed(aw.get("buy_escrow_flow_h")),
    ))

    # Live 2-Sided Bursar Book summary from read.db
    if conn is not None and "cltv_open_orders" in tbls:
        b_cnt, b_u, b_cr = conn.execute("SELECT COUNT(*), COALESCE(SUM(qty),0), COALESCE(SUM(escrow_cr),0) FROM cltv_open_orders").fetchone()
        s_str = ""
        if "cltv_sell_orders" in tbls:
            s_cnt, s_u, s_cr = conn.execute("SELECT COUNT(*), COALESCE(SUM(qty),0), COALESCE(SUM(value_cr),0) FROM cltv_sell_orders").fetchone()
            s_str = " | Open Sells: %d lines (%s u, %s cr listed)" % (int(s_cnt or 0), _fmt(s_u), _fmt(s_cr))
        lines.append("  2-Sided Bursar Book: Open Buys=%d lines (%s u, %s cr escrow)%s" % (int(b_cnt or 0), _fmt(b_u), _fmt(b_cr), s_str))

    if include_bs:
        bs = _acc.compute_balance_sheet(conn, fleet_json=fj, data_dir=data_dir)
        lines.append("\nBALANCE SHEET (LIVE NRV):")
        lines.append("  Net Worth=%s cr | Liquid Cash=%s (Wallets %s + Treasury %s) | Buy Escrow=%s | Vault NRV=%s | Hard Assets=%s (Hulls %s + Mods %s + Bases/Fac %s)" % (
            _fmt(bs.get("net_worth")), _fmt(bs.get("liquid_cash")), _fmt(bs.get("wallets")), _fmt(bs.get("treasury")),
            _fmt(bs.get("buy_escrow_cash")), _fmt(bs.get("vault_nrv")), _fmt(bs.get("hard_assets")),
            _fmt(bs.get("fleet_hulls")), _fmt(bs.get("fleet_modules")),
            _fmt(int(bs.get("stations_book") or 0) + int(bs.get("outposts_book") or 0) + int(bs.get("facility_invested") or 0)),
        ))

    if conn is not None:
        conn.close()
    return "\n".join(lines)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    def _val(flag, default=""):
        if flag in args:
            i = args.index(flag)
            if i + 1 < len(args):
                return args[i + 1]
        return default
    data_dir = _val("--data", DATA_DEFAULT)
    repo_root = _val("--root", REPO_DEFAULT)
    cmd = next((a for a in args if not a.startswith("--") and (args.index(a) == 0 or args[args.index(a) - 1] not in ("--data", "--root", "--window", "--wing"))), "network")
    if cmd == "network":
        print(cmd_network(data_dir=data_dir, repo_root=repo_root, include_rivals="--no-rivals" not in args))
    elif cmd == "kpis":
        print(cmd_kpis(data_dir=data_dir, repo_root=repo_root, window=_val("--window", "24h"), wing=_val("--wing", ""), goals_only="--goals-only" in args))
    elif cmd == "accounting":
        print(cmd_accounting(data_dir=data_dir, repo_root=repo_root, window=_val("--window", "24h"), include_bs="--no-bs" not in args))
    else:
        sys.exit("USAGE: network_ctrl.py network|kpis|accounting [--window 1h|6h|24h] [--wing 8A] [--goals-only] [--no-rivals] [--no-bs] [--data <dir>]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
