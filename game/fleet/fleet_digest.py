#!/usr/bin/env python3
"""fleet_digest.py -- one deterministic, worded snapshot of fleet economics for analysis and the decision models.

WHAT: reads data/fleet/kpi_snapshot.json (the KPI engine's 1h/6h/24h fleet, wing and division windows plus the
      Standing Goals) and data/fleet/kpi_signals.json, and returns:
        numbers  -- fleet P&L lines, cost shares, gaps to the 50% margin and EBIT par, per-wing value/ship and
                    value/fuel, per-division accrual vs realized cash, the Standing Goals
        text     -- the same facts as short sentences in which code has already done every comparison
                    ("Op margin 15.7% -- BELOW the 50% target by 34.3 points"), because decision models read
                    numbers as text and do not compute.
      Nothing is written; nothing in the fleet changes.
WHY:  2026-11-30 fleet-oracle toolkit (governance/system-one-decision-models.md section 10): every model call
      and every what-if starts from the same reproducible digest.

USAGE:
  fleet_digest.py [--window 6h] [--json]

Stdlib only. ASCII only.
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

FLEET = Path(__file__).resolve().parent
REPO = FLEET.parent.parent
DATA_DEFAULT = Path(os.environ.get("COLLECTIVE_DATA") or "/srv/collective/data")
MARGIN_TARGET_PCT = 50.0
SUPPORT_WINGS = ("4C", "5A", "6A", "6C", "7A", "7B", "8A")   # roles whose value is not captured as wing revenue

_NUM = re.compile(r"[-+]?\d[\d,]*\.?\d*")


def parse_num(text):
    """First number in a KPI string ('+285,774 cr/h' -> 285774.0); None when there is none."""
    m = _NUM.search(str(text or ""))
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def _read(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _f(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _vs(value, target, unit="", higher_better=True, digits=1):
    """'ABOVE/BELOW/AT the target by N' computed in code."""
    if value is None or target is None:
        return "no target comparison"
    gap = float(value) - float(target)
    if abs(gap) < 10 ** (-digits):
        return "AT target"
    good = (gap > 0) == higher_better
    word = "ABOVE" if gap > 0 else "BELOW"
    return "%s target by %s%s (%s)" % (word, ("%." + str(digits) + "f") % abs(gap), unit, "good" if good else "bad")


def build(data_dir=None, window="6h"):
    data = Path(data_dir) if data_dir else DATA_DEFAULT
    snap = _read(data / "fleet" / "kpi_snapshot.json", {})
    sig = _read(data / "fleet" / "kpi_signals.json", {})
    win = (snap.get("windows") or {}).get(window) or {}
    fl = win.get("fleet") or {}
    rev = _f(fl.get("realized_rev_h"))
    fuel_cr = _f(fl.get("paid_fuel_h"))
    cogs = _f(fl.get("other_cogs_h"))
    upkeep = _f(fl.get("station_upkeep_h"))
    ebit = _f(fl.get("core_ebit_h"))
    par = _f(fl.get("core_ebit_par_h"))
    margin = _f(fl.get("core_margin_pct"))
    wings = []
    fuel_units = 0.0
    for w in win.get("wings") or []:
        kp = [k for k in (w.get("kpis") or []) if isinstance(k, dict)]
        val_h = next((parse_num(k.get("v")) for k in kp if "cr/h" in str(k.get("v")) and "/ h" in str(k.get("k"))), None)
        ships = int(_f(w.get("ships")))
        fh = _f(w.get("fuel_h"))
        fuel_units += fh
        wings.append({
            "id": w.get("id"), "name": w.get("name"), "division": w.get("division"), "ships": ships,
            "working": int(_f(w.get("working"))), "idle": int(_f(w.get("idle"))), "idle_pct": _f(w.get("idle_pct")),
            "fuel_units_h": fh, "value_h": val_h, "value_per_ship_h": (val_h / ships) if (val_h is not None and ships) else None,
            "value_per_fuel": _f(w.get("rof")) if w.get("rof") is not None else None,
            "health_pct": _f(w.get("health_pct")), "status": w.get("status"),
            "support_role": str(w.get("id") or "")[:2] in SUPPORT_WINGS,
            "kpis": {str(k.get("k")): str(k.get("v")) for k in kp if isinstance(k, dict)},
        })
    divisions = []
    for d in win.get("divisions") or []:
        acc = _f(d.get("accrual_op_h"))
        cash = _f(d.get("recurring_cash_h"))
        divisions.append({"division": d.get("division"), "ships": int(_f(d.get("ships"))), "idle": int(_f(d.get("idle"))),
                          "accrual_op_h": acc, "recurring_cash_h": cash, "accrual_minus_cash_h": acc - cash,
                          "fuel_roi": d.get("fuel_roi"), "status": d.get("status")})
    numbers = {
        "window": window,
        "snapshot_age_min": round((time.time() - _f(snap.get("updated_at"), time.time())) / 60.0, 1),
        "revenue_h": rev, "paid_fuel_h": fuel_cr, "other_cogs_h": cogs, "station_upkeep_h": upkeep,
        "core_ebit_h": ebit, "core_ebit_par_h": par, "core_margin_pct": margin,
        "margin_gap_pts": round(MARGIN_TARGET_PCT - margin, 1),
        "ebit_needed_for_target_margin_h": round(rev * MARGIN_TARGET_PCT / 100.0, 0),
        "ebit_gap_to_target_margin_h": round(rev * MARGIN_TARGET_PCT / 100.0 - ebit, 0),
        "ebit_gap_to_par_h": round(par - ebit, 0),
        "fuel_share_of_rev_pct": round(100.0 * fuel_cr / rev, 1) if rev else None,
        "cogs_share_of_rev_pct": round(100.0 * cogs / rev, 1) if rev else None,
        "upkeep_share_of_rev_pct": round(100.0 * upkeep / rev, 1) if rev else None,
        "fleet_fuel_units_h": round(fuel_units, 0),
        "other_income_h": round(ebit - (rev - fuel_cr - cogs - upkeep), 0),
        "network_rev_h": _f(fl.get("network_rev_h")),
        "ships_total": int(_f(fl.get("total_ships"))), "ships_idle": int(_f(fl.get("idle_ships"))),
        "galaxy_median_min": _f(fl.get("galaxy_median_min")), "stranded_zero_fuel": int(_f(fl.get("stranded_zero_fuel"))),
        "bunker_avg_pct": _f(fl.get("bunker_avg_pct")), "supply_sla_pct": _f(fl.get("supply_sla_pct")),
        "wings": wings, "divisions": divisions,
        "goals": [{k: g.get(k) for k in ("id", "title", "value", "target", "sub", "pct", "status")} for g in snap.get("standing_goals") or []],
        "signals": {k: v for k, v in sig.items() if k != "updated_at"},
    }
    return {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "numbers": numbers, "text": to_text(numbers)}


def to_text(n):
    L = []
    L.append("FLEET ECONOMICS (%s window, KPI snapshot %.0f min old)" % (n["window"], n.get("snapshot_age_min") or 0))
    L.append("Realized revenue %+.0f cr/h; paid fuel %.0f cr/h (%s%% of revenue); other cost of goods %.0f cr/h (%s%%); station upkeep %.0f cr/h (%s%%)."
             % (n["revenue_h"], n["paid_fuel_h"], n["fuel_share_of_rev_pct"], n["other_cogs_h"], n["cogs_share_of_rev_pct"],
                n["station_upkeep_h"], n["upkeep_share_of_rev_pct"]))
    L.append("Core EBIT %+.0f cr/h -- %s; par is %.0f cr/h -- EBIT is %s." % (
        n["core_ebit_h"], "profitable" if n["core_ebit_h"] > 0 else "LOSS-MAKING", n["core_ebit_par_h"],
        _vs(n["core_ebit_h"], n["core_ebit_par_h"], " cr/h", digits=0)))
    L.append("Operating margin %.1f%% -- %s; reaching 50%% at today's revenue needs %.0f cr/h more EBIT." % (
        n["core_margin_pct"], _vs(n["core_margin_pct"], MARGIN_TARGET_PCT, " points"), max(0.0, n["ebit_gap_to_target_margin_h"])))
    L.append("Other income booked in Core EBIT (network fees, treasury-owned flows) %+.0f cr/h." % n.get("other_income_h", 0.0))
    L.append("Ships: %d total, %d idle; %d stranded with zero fuel. Galaxy intel median age %.1f min. Outpost bunkers %.1f%% full; supply SLA %.1f%%."
             % (n["ships_total"], n["ships_idle"], n["stranded_zero_fuel"], n["galaxy_median_min"], n["bunker_avg_pct"], n["supply_sla_pct"]))
    L.append("")
    L.append("DIVISIONS (accrual operating value vs realized recurring cash per hour)")
    for d in sorted(n["divisions"], key=lambda x: -x["accrual_minus_cash_h"]):
        flag = "accrual far exceeds cash -- value is produced but not turned into credits" if d["accrual_minus_cash_h"] > 50000 else (
            "cash roughly matches accrual" if abs(d["accrual_minus_cash_h"]) <= 50000 else "cash exceeds accrual")
        L.append("- %s: %d ships, %d idle; accrual %+.0f cr/h vs cash %+.0f cr/h -- %s; fuel ROI %s; status %s."
                 % (d["division"], d["ships"], d["idle"], d["accrual_op_h"], d["recurring_cash_h"], flag, d["fuel_roi"], d["status"]))
    L.append("")
    L.append("WINGS (value per ship and per fuel unit; support wings create value other wings book)")
    ranked = [w for w in n["wings"] if w["value_per_ship_h"] is not None and not w["support_role"]]
    ranked.sort(key=lambda w: -w["value_per_ship_h"])
    for i, w in enumerate(ranked):
        tier = "TOP third" if i < len(ranked) / 3 else ("BOTTOM third" if i >= 2 * len(ranked) / 3 else "middle third")
        L.append("- %s %s: %d ships (%d idle), %+.0f cr/h total, %.0f cr/h per ship (%s of earning wings), %s value per fuel unit; status %s."
                 % (w["id"], w["name"], w["ships"], w["idle"], w["value_h"], w["value_per_ship_h"], tier,
                    ("%.2fx" % w["value_per_fuel"]) if w["value_per_fuel"] is not None else "n/a", w["status"]))
    for w in n["wings"]:
        if w["support_role"] or w["value_per_ship_h"] is None:
            L.append("- %s %s (support role): %d ships; %s; status %s." % (
                w["id"], w["name"], w["ships"], "; ".join("%s %s" % (k, v) for k, v in list(w["kpis"].items())[:3]), w["status"]))
    L.append("")
    L.append("STANDING GOALS")
    for g in n["goals"]:
        L.append("- %s %s: %s vs target %s (%s); status %s." % (g["id"], g["title"], g["value"], g["target"], g.get("sub") or "", g["status"]))
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Deterministic worded fleet digest.")
    ap.add_argument("--window", default="6h", choices=("1h", "6h", "24h"))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--data", default=str(DATA_DEFAULT))
    a = ap.parse_args(argv)
    d = build(a.data, a.window)
    print(json.dumps(d["numbers"], indent=1) if a.json else d["text"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
