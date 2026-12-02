#!/usr/bin/env python3
"""whatif.py -- deterministic first-order what-if simulator for fleet economics (analysis only).

WHAT: starts from fleet_digest.build() and answers "what happens to Core EBIT and operating margin if ...":
        levers    -- one-at-a-time sensitivities with standard magnitudes, ranked by EBIT gain per hour:
                     value realization (+5 points of produced value turned into realized revenue), paid fuel
                     credits -25%, other COGS -10%, station upkeep -25%, idle
                     ships put to work, and the best ship shifts from low- to high-value earning wings.
        scenario  -- several levers composed into one projected P&L (--set name=value, repeatable).
      Every result carries its assumptions. These are first-order estimates from a linear model of the KPI
      snapshot -- a screen for where to look, never a measured result. Confirm any lever with a one-wing live
      trial (rule R22) before trusting it.
RULES: reads only; nothing in the fleet changes. Numbers come from code, never from a model.
WHY:  2026-11-30 fleet-oracle toolkit: the evaluator in the propose -> verify -> judge loop (LLM-Modulo).

USAGE:
  whatif.py levers [--window 6h] [--json]
  whatif.py scenario --set fuel_cut_pct=25 --set cogs_cut_pct=10 --set realization_pts=5 --set shift=7B:3E:3 [--json]
    names: fuel_cut_pct, cogs_cut_pct, upkeep_cut_pct, realization_pts, revenue_growth_pct, idle_to_work=1,
           shift=<from_wing>:<to_wing>:<ships> (repeatable)

Stdlib only. ASCII only.
"""

import argparse
import json
import sys
from pathlib import Path

FLEET = Path(__file__).resolve().parent
sys.path.insert(0, str(FLEET))
import fleet_digest  # noqa: E402

SHIFT_DIMINISHING = 0.6           # an added ship earns this share of the receiving wing's average (crowding, depletion)


def _state(numbers):
    wings = numbers["wings"]
    value_total = sum(w["value_h"] for w in wings if w.get("value_h"))
    rev = float(numbers["revenue_h"])
    return {
        "revenue_h": rev, "paid_fuel_h": float(numbers["paid_fuel_h"]), "other_cogs_h": float(numbers["other_cogs_h"]),
        "station_upkeep_h": float(numbers["station_upkeep_h"]), "other_income_h": float(numbers.get("other_income_h") or 0.0),
        "value_produced_h": value_total, "realization": (rev / value_total) if value_total else None,
    }


def pnl(st):
    ebit = st["revenue_h"] - st["paid_fuel_h"] - st["other_cogs_h"] - st["station_upkeep_h"] + st["other_income_h"]
    return {"revenue_h": round(st["revenue_h"]), "core_ebit_h": round(ebit),
            "core_margin_pct": round(100.0 * ebit / st["revenue_h"], 1) if st["revenue_h"] else None}


def _wing(numbers, wid):
    """Wing by id; '2A' also finds the combined wing '2A-2B' (models often name one half)."""
    want = str(wid).strip().upper()
    exact = next((w for w in numbers["wings"] if str(w["id"]).upper() == want), None)
    if exact:
        return exact
    return next((w for w in numbers["wings"] if want in str(w["id"]).upper().split("-")), None)


def apply_lever(st, numbers, name, value, notes):
    """Mutate the P&L state `st` by one lever; append assumptions to `notes`."""
    s = dict(st)
    if name == "fuel_cut_pct":
        s["paid_fuel_h"] *= (1.0 - float(value) / 100.0)
        notes.append("paid fuel credits cut %.0f%% (own-harvest fuel cells instead of bought fuel, or less burn) with output unchanged" % float(value))
    elif name == "cogs_cut_pct":
        s["other_cogs_h"] *= (1.0 - float(value) / 100.0)
        notes.append("other COGS cut %.0f%% with revenue unchanged (no volume loss assumed)" % float(value))
    elif name == "upkeep_cut_pct":
        s["station_upkeep_h"] *= (1.0 - float(value) / 100.0)
        notes.append("station upkeep cut %.0f%% with network revenue unchanged" % float(value))
    elif name == "revenue_growth_pct":
        s["revenue_h"] *= (1.0 + float(value) / 100.0)
        notes.append("realized revenue +%.0f%% with costs unchanged" % float(value))
    elif name == "realization_pts":
        if s.get("realization") is not None:
            add = s["value_produced_h"] * float(value) / 100.0
            s["revenue_h"] += add
            s["realization"] = s["realization"] + float(value) / 100.0
            notes.append("realization: %.0f cr/h of produced value (mostly mining accrual at fair price) earns %.1f%% as realized revenue today; "
                         "+%.0f points sells %.0f cr/h more. Assumes buy walls absorb it at fair price -- check market_guard depth" %
                         (s["value_produced_h"], 100.0 * st["realization"], float(value), add))
    elif name == "idle_to_work":
        add = 0.0
        for w in numbers["wings"]:
            if w["idle"] and w.get("value_h") and w["working"] and not w["support_role"]:
                add += w["idle"] * (w["value_h"] / w["working"])
        add_rev = add * (s["realization"] or 0.0)
        s["revenue_h"] += add_rev
        notes.append("idle ships in earning wings work at their wing's average value, realized at the fleet realization rate: +%.0f cr/h" % add_rev)
    elif name == "shift":
        frm, to, n = str(value).split(":")
        a, b, n = _wing(numbers, frm), _wing(numbers, to), int(n)
        if not a or not b or not a.get("value_per_ship_h") or not b.get("value_per_ship_h"):
            notes.append("shift %s: unknown wing or wing without a value metric -- ignored" % value)
            return s
        gross = n * (b["value_per_ship_h"] * SHIFT_DIMINISHING - a["value_per_ship_h"])
        s["revenue_h"] += gross * (s["realization"] or 0.0)
        notes.append("shift %d ships %s -> %s: receiving ships earn %.0f%% of %s's average (%.0f), giving ships lose %s's average (%.0f); "
                     "gross value %+.0f cr/h realized at the fleet rate%s; hull fit and module needs ignored" %
                     (n, a["id"], b["id"], 100 * SHIFT_DIMINISHING, b["id"], b["value_per_ship_h"], a["id"], a["value_per_ship_h"], gross,
                      "; WARNING %s is a support role whose value other wings book" % a["id"] if a["support_role"] else ""))
    else:
        notes.append("unknown lever %s -- ignored" % name)
    return s


def scenario(numbers, settings):
    st0 = _state(numbers)
    st = dict(st0)
    notes = []
    for name, value in settings:
        st = apply_lever(st, numbers, name, value, notes)
    base, new = pnl(st0), pnl(st)
    return {"baseline": base, "projected": new, "delta_ebit_h": new["core_ebit_h"] - base["core_ebit_h"],
            "settings": [[k, v] for k, v in settings], "assumptions": notes,
            "realization_baseline_pct": round(100.0 * st0["realization"], 1) if st0["realization"] is not None else None}


def standard_levers(numbers):
    rows = []
    for label, settings in (("Turn +5 pts more produced value into realized sales", [("realization_pts", 5)]),
                            ("Paid fuel credits -25% (self-supplied fuel or less burn)", [("fuel_cut_pct", 25)]),
                            ("Other COGS -10%", [("cogs_cut_pct", 10)]),
                            ("Station upkeep -25%", [("upkeep_cut_pct", 25)]),
                            ("Put every idle earning ship to work", [("idle_to_work", 1)])):
        r = scenario(numbers, settings)
        rows.append({"lever": label, "delta_ebit_h": r["delta_ebit_h"], "projected_margin_pct": r["projected"]["core_margin_pct"],
                     "settings": r["settings"], "assumptions": r["assumptions"]})
    earn = [w for w in numbers["wings"] if w.get("value_per_ship_h") and not w["support_role"] and w["ships"] >= 4]
    shifts = []
    for a in earn:
        for b in earn:
            if a is b or b["value_per_ship_h"] * SHIFT_DIMINISHING <= a["value_per_ship_h"]:
                continue
            n = max(1, int(round(a["ships"] * 0.1)))
            r = scenario(numbers, [("shift", "%s:%s:%d" % (a["id"], b["id"], n))])
            shifts.append({"lever": "Shift %d ships %s -> %s" % (n, a["id"], b["id"]), "delta_ebit_h": r["delta_ebit_h"],
                           "projected_margin_pct": r["projected"]["core_margin_pct"], "settings": r["settings"], "assumptions": r["assumptions"]})
    shifts.sort(key=lambda x: -x["delta_ebit_h"])
    rows.extend(shifts[:3])
    rows.sort(key=lambda x: -x["delta_ebit_h"])
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description="Deterministic what-if simulator (analysis only).")
    ap.add_argument("cmd", choices=("levers", "scenario"))
    ap.add_argument("--window", default="6h", choices=("1h", "6h", "24h"))
    ap.add_argument("--set", action="append", default=[])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--data", default=None)
    a = ap.parse_args(argv)
    numbers = fleet_digest.build(a.data, a.window)["numbers"]
    if a.cmd == "levers":
        rows = standard_levers(numbers)
        base = pnl(_state(numbers))
        if a.json:
            print(json.dumps({"baseline": base, "levers": rows}, indent=1))
            return 0
        print("BASELINE (%s): revenue %+d cr/h, Core EBIT %+d cr/h, margin %s%%" % (a.window, base["revenue_h"], base["core_ebit_h"], base["core_margin_pct"]))
        for r in rows:
            print("%+9d cr/h  -> margin %5s%%  %s" % (r["delta_ebit_h"], r["projected_margin_pct"], r["lever"]))
            for n in r["assumptions"]:
                print("            assumes: %s" % n)
        print("First-order estimates from a linear model of the KPI snapshot; confirm with a one-wing trial before acting.")
        return 0
    settings = []
    for s in a.set:
        k, _, v = s.partition("=")
        settings.append((k.strip(), v.strip()))
    r = scenario(numbers, settings)
    if a.json:
        print(json.dumps(r, indent=1))
    else:
        print("BASELINE  : %s" % r["baseline"])
        print("PROJECTED : %s  (delta %+d cr/h)" % (r["projected"], r["delta_ebit_h"]))
        for n in r["assumptions"]:
            print("assumes: %s" % n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
