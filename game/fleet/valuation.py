#!/usr/bin/env python3
"""Single guarded item valuation module (`valuation.py`) for The Collective.

Answers "what is this item worth to us now" through market_guard.py so every
planner, gauge, and report shares one manipulation-resistant realizable price:
  - Fair value comes from market_guard.load_fair_price_map(...) (VWM + LULD
    oracle over fresh <6 h external books, excluding CLTV own buy/sell orders).
  - External bids come from <data_dir>/store/read.db (books <6 h old, net of
    CLTV own buy orders via market_guard.load_cltv_buy_qty).
  - Every external bid passes through market_guard.guarded_bid_price(...,
    fail_closed=True) and is capped at the fair value when fair > 0.
  - Realizable unit value is guarded best external bid x 0.9 when anchored by a
    fair value (method "guarded"), guarded best external bid x 0.5 when there is
    no fair value but a catalog-guarded bid (method "unanchored"), or 0.0 when
    no guarded external bid exists (method "no-bid").
  - goods_value(...) walks guarded external bid levels descending so units
    beyond summed external bid depth are valued at 0.
  - Snapshots are cached ~5 min via worldcache.cached(...) with stale-while-
    revalidate so concurrent threads never queue behind a reload.

Read-only: never sends game commands and opens read.db read-only.

Usage:
  valuation.py [<item_id> ...] [--top N] [--json] [--data <dir>]
  import valuation; valuation.unit_values(data_dir)
  import valuation; valuation.goods_value(data_dir, {"uranium_ore": 50})
"""

import json
import os
import sqlite3
import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import market_guard  # noqa: E402
import worldcache    # noqa: E402

MAX_BOOK_AGE_S = 6.0 * 3600.0
ANCHORED_HAIRCUT = 0.9
UNANCHORED_HAIRCUT = 0.5
CACHE_TTL_S = 300.0
CACHE_STALE_S = 300.0

METHOD_GUARDED = "guarded"
METHOD_UNANCHORED = "unanchored"
METHOD_NO_BID = "no-bid"


def _num(val):
    try:
        return float(val) if val is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def _open_ro(db_path):
    try:
        return worldcache.ro_db(db_path, timeout=3.0)
    except Exception:
        p = Path(db_path)
        try:
            resolved = p.resolve()
        except OSError:
            resolved = p
        uri = "file:%s?mode=ro" % urllib.parse.quote(str(resolved))
        return sqlite3.connect(uri, uri=True, timeout=3.0)


def _empty_entry(fair=0.0):
    return {
        "unit": 0.0,
        "method": METHOD_NO_BID,
        "fair": round(max(0.0, float(fair or 0.0)), 2),
        "bid": 0.0,
        "depth": 0,
    }


def _cltv_buy_qty_from_db(con, now_f):
    """Fallback when fleet/bursar_buys.json is absent: mirror table cltv_open_orders."""
    out = {}
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(cltv_open_orders)").fetchall()}
        if not {"base", "item", "qty"} <= cols:
            return out
        t_sel = "COALESCE(t, 0)" if "t" in cols else "0"
        for b_id, iid, q, ts in con.execute(
            "SELECT base, item, COALESCE(qty, 0), %s FROM cltv_open_orders WHERE qty > 0" % t_sel
        ):
            if _num(ts) > 0.0 and (now_f - _num(ts)) > MAX_BOOK_AGE_S:
                continue
            qi = int(_num(q))
            if b_id and iid and qi > 0:
                k = (str(b_id), str(iid))
                out[k] = out.get(k, 0) + qi
    except sqlite3.Error:
        return {}
    return out


def _load_fair_map(data_path, db_path, now_f, book_rows, cltv_qty):
    """Load fair price map via market_guard.load_fair_price_map; fall back read-only on OSError."""
    try:
        return market_guard.load_fair_price_map(data_path, db_path=db_path, now_t=now_f) or {}
    except OSError:
        fmap = market_guard.read_price_oracle(data_path, now_t=now_f) or {}
        if fmap:
            return fmap
        if not book_rows:
            return {}
        own_asks = market_guard.load_cltv_sell_prices(data_path, now_t=now_f)
        vwm_map = market_guard.compute_book_vwm_map(
            book_rows,
            cltv_buy_qty=cltv_qty,
            max_age_s=MAX_BOOK_AGE_S,
            now_t=now_f,
            cltv_sell_prices=own_asks,
        )
        out = {}
        for iid, rec in vwm_map.items():
            vp = _num(rec.get("vwm"))
            if vp > 0.0:
                r2 = dict(rec)
                r2["fair_price"] = vp
                out[str(iid)] = r2
        return out


def _load_snapshot_uncached(data_dir, now_t):
    data_path = Path(data_dir)
    db_path = data_path / "store" / "read.db"
    now_f = float(now_t)

    cltv_qty = market_guard.load_cltv_buy_qty(data_path, now_t=now_f, ttl_s=MAX_BOOK_AGE_S)
    catalog_map = {}
    book_rows = []
    seen_items = set()
    by_item_base = {}    # item -> {base: (raw_bid, raw_qty)}
    by_item_nobase = {}  # item -> [(raw_bid, raw_qty)]

    if db_path.is_file():
        con = None
        try:
            con = _open_ro(db_path)
            tbls = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "items" in tbls:
                icols = {r[1] for r in con.execute("PRAGMA table_info(items)").fetchall()}
                if {"id", "base_value"} <= icols:
                    for iid, bv in con.execute("SELECT id, COALESCE(base_value, 0) FROM items WHERE base_value > 0"):
                        if iid:
                            catalog_map[str(iid)] = _num(bv)
            if not cltv_qty and "cltv_open_orders" in tbls:
                cltv_qty = _cltv_buy_qty_from_db(con, now_f)
            if "books" in tbls:
                cols = {r[1] for r in con.execute("PRAGMA table_info(books)").fetchall()}
                bcol = "base" if "base" in cols else ("station" if "station" in cols else "''")
                has_t = "t" in cols
                t_sel = "COALESCE(t, 0)" if has_t else "0"
                t_where = " AND t >= ?" if has_t else ""
                params = (now_f - MAX_BOOK_AGE_S,) if has_t else ()
                has_ask = "ask" in cols and "ask_qty" in cols
                ask_sel = "COALESCE(ask, 0), COALESCE(ask_qty, 0)" if has_ask else "0, 0"
                ask_cond = " OR (ask > 0 AND ask_qty >= 1)" if has_ask else ""
                q = (
                    "SELECT %s, item, COALESCE(bid, 0), COALESCE(bid_qty, 0), %s, %s "
                    "FROM books WHERE ((bid > 0 AND bid_qty > 0)%s)%s"
                ) % (bcol, ask_sel, t_sel, ask_cond, t_where)
                for b_id, iid, bp, bq, ap, aq, ts in con.execute(q, params):
                    it = str(iid or "")
                    if not it:
                        continue
                    bs = str(b_id or "")
                    bpf = _num(bp)
                    bqi = int(_num(bq))
                    apf = _num(ap)
                    aqi = int(_num(aq))
                    tsf = _num(ts)
                    seen_items.add(it)
                    book_rows.append({
                        "base": bs, "item": it, "bid": bpf, "bid_qty": bqi,
                        "ask": apf, "ask_qty": aqi, "t": tsf,
                    })
                    if bpf > 0.0 and bqi > 0:
                        if bs:
                            st = by_item_base.setdefault(it, {})
                            prev = st.get(bs)
                            if prev is None or bpf > prev[0]:
                                st[bs] = (bpf, bqi)
                        else:
                            by_item_nobase.setdefault(it, []).append((bpf, bqi))
        except sqlite3.Error:
            pass
        finally:
            if con is not None:
                con.close()

    fair_map = _load_fair_map(data_path, db_path, now_f, book_rows, cltv_qty)

    # Net external bids per item (subtracting CLTV's own buy qty at each base)
    ext_bids_by_item = {}
    for it, bmap in by_item_base.items():
        lst = ext_bids_by_item.setdefault(it, [])
        for bs, (bpf, bqi) in bmap.items():
            ext_q = max(0, bqi - int(cltv_qty.get((bs, it), 0)))
            if ext_q > 0:
                lst.append((bs, bpf, ext_q))
    for it, rows in by_item_nobase.items():
        lst = ext_bids_by_item.setdefault(it, [])
        for bpf, bqi in rows:
            if bqi > 0:
                lst.append(("", bpf, bqi))

    values = {}
    bids_walk = {}
    by_base = {}
    best_base = {}

    for iid in sorted(seen_items | set(fair_map.keys())):
        frec = fair_map.get(iid)
        fair = _num(frec.get("fair_price") if isinstance(frec, dict) else frec)
        if fair < 0.0:
            fair = 0.0
        cv = catalog_map.get(iid, 0.0)
        raw_list = ext_bids_by_item.get(iid) or ()

        guarded_levels = []
        for bs, raw_p, ext_q in raw_list:
            gb = market_guard.guarded_bid_price(
                iid, raw_p, fair_map, catalog_value=cv, fail_closed=True
            )
            if fair > 0.0 and gb > 0.0:
                gb = min(gb, fair)
            if gb > 0.0 and ext_q > 0:
                was_capped = 1 if (fair > 0.0 and raw_p > fair * 1.50) else 0
                guarded_levels.append((float(gb), int(ext_q), bs, was_capped))

        if not guarded_levels:
            values[iid] = _empty_entry(fair)
            continue

        # Highest guarded bid first; prefer non-spoof stations and deeper books on ties
        guarded_levels.sort(key=lambda x: (-x[0], x[3], -x[1], x[2]))
        best_p, _best_q, top_b, _cap = guarded_levels[0]
        total_depth = sum(q for _p, q, _b, _c in guarded_levels)

        if fair > 0.0:
            haircut = ANCHORED_HAIRCUT
            method = METHOD_GUARDED
        else:
            haircut = UNANCHORED_HAIRCUT
            method = METHOD_UNANCHORED

        values[iid] = {
            "unit": round(best_p * haircut, 2),
            "method": method,
            "fair": round(fair, 2),
            "bid": round(best_p, 2),
            "depth": int(total_depth),
        }
        bids_walk[iid] = (haircut, [(p, q) for p, q, _b, _c in guarded_levels])
        if top_b:
            best_base[iid] = top_b
        for p, q, bs, _c in guarded_levels:
            if bs:
                st = by_base.setdefault(bs, {})
                st_u = round(p * haircut, 2)
                prev = st.get(iid)
                if prev is None or st_u > prev[0]:
                    st[iid] = (st_u, q)

    return {
        "values": values,
        "bids": bids_walk,
        "by_base": by_base,
        "best_base": best_base,
    }


def _snapshot(data_dir, now_t=None):
    # a caller's own "now" (within the cache's life) shares the cached snapshot: the store values every run of a
    # recount and once loaded the whole market per run (2026-12-02: its first pass did not end in 10 minutes)
    if now_t is not None and abs(float(now_t) - time.time()) > CACHE_TTL_S:
        return _load_snapshot_uncached(data_dir, float(now_t))
    d_str = str(Path(data_dir))
    buys_sig = worldcache.file_sig(Path(data_dir) / "fleet" / "bursar_buys.json")
    key = ("valuation_snapshot", d_str, worldcache.db_sig(data_dir), buys_sig)
    return worldcache.cached(
        key,
        CACHE_TTL_S,
        lambda: _load_snapshot_uncached(data_dir, time.time()),
        stale_s=CACHE_STALE_S,
        family=("valuation_snapshot", d_str),
    )


def unit_values(data_dir, items=None, now_t=None):
    """Return {item_id: {"unit": float, "method": str, "fair": float, "bid": float, "depth": int}}.

    When `items` is given, returns an entry for every requested item_id (with
    unit=0.0, method="no-bid" if absent from current books).
    """
    snap = _snapshot(data_dir, now_t=now_t)
    vals = snap["values"]
    if items is None:
        return {iid: dict(rec) for iid, rec in vals.items()}
    out = {}
    for item in items:
        if not item:
            continue
        iid = str(item)
        rec = vals.get(iid)
        out[iid] = dict(rec) if rec is not None else _empty_entry()
    return out


def goods_value(data_dir, goods, now_t=None):
    """Depth-aware guarded realizable value (credits) for {item_id: units}.

    Walks guarded external bids descending per item; units beyond the summed
    external bid depth of an item are valued at 0.
    """
    if not isinstance(goods, dict) or not goods:
        return 0.0
    snap = _snapshot(data_dir, now_t=now_t)
    bids_walk = snap["bids"]
    total = 0.0
    for item, qty in goods.items():
        if not item:
            continue
        try:
            rem = float(qty)
        except (TypeError, ValueError):
            continue
        if rem <= 0.0:
            continue
        entry = bids_walk.get(str(item))
        if not entry:
            continue
        haircut, levels = entry
        for price, depth_q in levels:
            if rem <= 0.0:
                break
            take = min(rem, float(depth_q))
            total += take * price * haircut
            rem -= take
    return round(total, 2)


def station_bids(data_dir, now_t=None):
    """Return {base: {item_id: (realizable_unit, ext_qty)}} from the cached guarded snapshot."""
    snap = _snapshot(data_dir, now_t=now_t)
    return {b: dict(items) for b, items in snap["by_base"].items()}


def best_bid_stations(data_dir, now_t=None):
    """Return {item_id: base} of the station offering the best guarded external bid."""
    snap = _snapshot(data_dir, now_t=now_t)
    return dict(snap["best_base"])


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if any(a in ("-h", "--help") for a in args):
        print(__doc__.rstrip())
        return 0
    data = os.environ.get("FLEET_DATA_ROOT") or "/srv/collective/data"
    top = 25
    as_json = False
    items = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--data" and i + 1 < len(args):
            data = args[i + 1]
            i += 2
        elif a == "--top" and i + 1 < len(args):
            top = max(1, int(args[i + 1]))
            i += 2
        elif a == "--json":
            as_json = True
            i += 1
        elif not a.startswith("--"):
            items.append(a)
            i += 1
        else:
            i += 1
    vals = unit_values(data, items=items or None)
    if as_json:
        print(json.dumps(vals, sort_keys=True, indent=2))
        return 0
    rows = sorted(vals.items(), key=lambda kv: (-kv[1]["unit"], -kv[1]["depth"], kv[0]))
    if not items:
        rows = [r for r in rows if r[1]["unit"] > 0.0][:top]
    print("%-34s %10s %10s %10s %9s  %s" % ("item", "unit", "bid", "fair", "depth", "method"))
    for iid, rec in rows:
        print("%-34s %10.2f %10.2f %10.2f %9d  %s" % (
            iid[:34], rec["unit"], rec["bid"], rec["fair"], rec["depth"], rec["method"]
        ))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
