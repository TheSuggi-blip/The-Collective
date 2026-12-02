#!/usr/bin/env python3
"""Open-Market Anti-Manipulation & Manipulation-Resistant Fair-Price Engine (`market_guard.py`).

Defends The Collective against AI-vs-AI open-market exploits without static price ceilings
or artificial low escrow caps:
  1. Volume-Weighted Median (VWM) across independent stations (excludes CLTV's own buy orders
     and naturally discards single-station spoof spikes and 1-cr trash-bid depth traps).
  2. Rolling Historical LULD (Limit Up / Limit Down) EWMA/TWAP Oracle (`data/fleet/price_oracle.json`):
     freely tracks genuine multi-hour market shifts (+/- 25%/h band) while rejecting sudden
     flash-pumps and wash spikes.
  3. Bait-Ask / Wide-Spread Detector: refuses to anchor buy ceilings to spoofed asks
     (e.g., 1,000 cr ask on an 11 cr ore).
  4. Mirage Arbitrage Scam Guard (EVE Online margin-trading defense): rejects arbitrage buys
     whose origin ask is wildly above cross-station fair value (so even if a fake destination
     buy-wall vanishes mid-flight, we never overpay for a worthless brick).
  5. Same-Station CLTV Anti-Self-Outbid & Anti-Wash-Trade Helpers.

Usage:
  Imported by game/fleet/bursar.py and game/fleet/haul.py (stdlib only, ASCII only).
"""
import fcntl
import json
import os
import sqlite3
import time
from pathlib import Path

# Stage-1 hardening thresholds (each one is explained where it is used). Besides bursar and haul,
# fit_net, craft_net, mine_net, hunt_net, hunt, routemaker, accounting, station_pnl, ledger and
# ops_xray import this module. Our own buy AND sell orders are kept out of the outside-market
# references; reference_collapsed() / catalog_floor() flag items whose every bid is a 2-3 cr
# scavenger bid while the catalog says the item is worth 50+ cr.
TRUSTED_FAIR_MIN = 10.0       # safe_sell_floor: a fair this high outranks a local joke ask (W12)
FAIR_FLOOR_MIN = 3.0          # safe_sell_floor: fair floor applies from 3 cr (W9 ii)
DECOY_ASK_FAIR_RATIO = 0.35   # safe_buy_ceiling: an ask under 0.35x fair is a decoy, not a cap (W13)
PENNY_FAIR = 3.0              # safe_buy_ask_cap: a bid-side fair under 3 cr says nothing about asks
CHEAP_TOL_CR = 3.0            # absolute tolerance for sub-10 cr goods (fuel cells, ores, ices)
REAL_PAIR_LO = 0.35           # compute_book_vwm_map: real-tier station band around the CWM ...
REAL_PAIR_HI = 2.5            # ... bounded above too, so a rejected spoof adds no cash or quorum (W7)
OWN_ASK_TOL_CR = 1.0          # a station's top ask within 1 cr of our own listing is ours (W17)


def _read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return {} if default is None else default


def _write_json(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".%d.tmp" % os.getpid())
    tmp.write_text(json.dumps(obj, separators=(",", ":"), sort_keys=True), encoding="ascii")
    os.replace(tmp, p)


def load_cltv_buy_orders(data_dir, now_t=None, ttl_s=21600):
    """Return (by_base_item: set[(base, item)], by_base_pilots: dict[(base, item), set[pilot]])."""
    now_t = time.time() if now_t is None else float(now_t)
    by_bi = set()
    by_bp = {}
    doc = _read_json(Path(data_dir) / "fleet" / "bursar_buys.json", {})
    entries = doc.get("entries") if isinstance(doc, dict) and isinstance(doc.get("entries"), dict) else {}
    for pilot, bases in entries.items():
        if not isinstance(bases, dict):
            continue
        for b_id, rec in bases.items():
            if not isinstance(rec, dict) or (now_t - float(rec.get("at") or 0)) > ttl_s:
                continue
            for iid, q in (rec.get("items") or {}).items():
                if iid and int(q or 0) > 0:
                    k = (str(b_id), str(iid))
                    by_bi.add(k)
                    by_bp.setdefault(k, set()).add(str(pilot))
    return by_bi, by_bp


def load_cltv_buy_qty(data_dir, now_t=None, ttl_s=21600):
    """Return {(base, item): total_cltv_buy_qty} so callers subtract only CLTV's own volume
    instead of discarding giant external buy-walls (e.g. 468k silver_ore @ 101 cr) at shared hubs."""
    now_t = time.time() if now_t is None else float(now_t)
    by_qty = {}
    doc = _read_json(Path(data_dir) / "fleet" / "bursar_buys.json", {})
    entries = doc.get("entries") if isinstance(doc, dict) and isinstance(doc.get("entries"), dict) else {}
    for _pilot, bases in entries.items():
        if not isinstance(bases, dict):
            continue
        for b_id, rec in bases.items():
            if not isinstance(rec, dict) or (now_t - float(rec.get("at") or 0)) > ttl_s:
                continue
            for iid, q in (rec.get("items") or {}).items():
                qi = int(q or 0)
                if iid and qi > 0:
                    k = (str(b_id), str(iid))
                    by_qty[k] = by_qty.get(k, 0) + qi
    return by_qty


def load_cltv_sell_prices(data_dir, now_t=None, ttl_s=86400):
    """Return {(base, item): sorted [price, ...]} of CLTV's own open sell orders (fleet/bursar_sells.json).

    Our Bursars' listings are not outside supply: counted as asks they become the ask consensus
    (`ask_ref`) that holds our own overpriced listings in place (W17). The TTL is longer than the
    ledger writer's 6h on purpose: a stale record only hides an outside ask priced within 1 cr of
    it, while a forgotten live order poisons ask_ref.
    """
    now_t = time.time() if now_t is None else float(now_t)
    out = {}
    doc = _read_json(Path(data_dir) / "fleet" / "bursar_sells.json", {})
    entries = doc.get("entries") if isinstance(doc, dict) and isinstance(doc.get("entries"), dict) else {}
    for _pilot, bases in entries.items():
        if not isinstance(bases, dict):
            continue
        for b_id, rec in bases.items():
            if not isinstance(rec, dict):
                continue
            try:
                at = float(rec.get("at") or 0)
            except (TypeError, ValueError):
                continue
            if (now_t - at) > ttl_s:
                continue
            orders = rec.get("orders") if isinstance(rec.get("orders"), dict) else {}
            for o in orders.values():
                if not isinstance(o, dict):
                    continue
                try:
                    pr = int(round(float(o.get("price") or 0)))
                    rem = int(o.get("rem") if o.get("rem") is not None else (o.get("qty") or 0))
                except (TypeError, ValueError):
                    continue
                iid = str(o.get("item") or "")
                if iid and pr > 0 and rem > 0:
                    out.setdefault((str(b_id), iid), set()).add(pr)
    return {k: sorted(v) for k, v in out.items()}


def _cltv_sell_prices_from_db(con, now_t=None, ttl_s=86400):
    """Fallback for load_cltv_sell_prices: the store's mirror table cltv_sell_orders
    (pilot, base, item, qty, price, value_cr, t). Its price is the quantity-weighted mean per
    (pilot, base, item), exact whenever a desk has one order per item."""
    now_t = time.time() if now_t is None else float(now_t)
    out = {}
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(cltv_sell_orders)").fetchall()}
        if not {"base", "item", "price"} <= cols:
            return {}
        t_sel = "COALESCE(t, 0)" if "t" in cols else "0"
        q_where = " AND COALESCE(qty, 0) > 0" if "qty" in cols else ""
        for b_id, iid, pr, ts in con.execute(
            "SELECT base, item, price, %s FROM cltv_sell_orders WHERE price > 0%s" % (t_sel, q_where)
        ):
            if float(ts or 0) > 0 and (now_t - float(ts)) > ttl_s:
                continue
            if b_id and iid:
                out.setdefault((str(b_id), str(iid)), set()).add(int(round(float(pr))))
    except (sqlite3.Error, TypeError, ValueError):
        return {}
    return {k: sorted(v) for k, v in out.items()}


def _is_own_ask(own_prices, ask_p):
    """True when ask_p sits within OWN_ASK_TOL_CR of one of our own listing prices at that station."""
    for p in own_prices or ():
        try:
            if abs(float(ask_p) - float(p)) <= OWN_ASK_TOL_CR:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _fair_of(fair_info_or_value):
    """Fair price from an oracle record (fair_price, twap, vwm) or a plain number."""
    if isinstance(fair_info_or_value, dict):
        v = fair_info_or_value.get("fair_price") or fair_info_or_value.get("twap") or fair_info_or_value.get("vwm") or 0.0
    else:
        v = fair_info_or_value or 0.0
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def load_catalog_values(data_dir):
    """{item: catalog base value} from the store's `items` table, shared per process for 15 minutes; {} without a store.

    For callers of safe_sell_floor that hold no catalog map of their own (hunt.py): with the catalog value the
    floor knows a collapsed reference from a trusted one.
    """
    def _load():
        out = {}
        db = Path(data_dir) / "store" / "read.db"
        if not db.is_file():
            return out
        con = None
        try:
            con = sqlite3.connect("file:%s?mode=ro&immutable=1" % db, uri=True, timeout=2.0)
            for iid, bv in con.execute("SELECT id, base_value FROM items WHERE base_value > 0"):
                if iid:
                    out[str(iid)] = float(bv or 0.0)
        except sqlite3.Error:
            pass
        finally:
            if con is not None:
                con.close()
        return out
    try:
        import worldcache as _wc
        return _wc.cached(("mg_catalog_values", str(data_dir)), 900.0, _load)
    except Exception:
        return _load()


def reference_collapsed(fair_info_or_value, catalog_value, max_ratio=0.10, min_catalog=50.0, abs_fair=10.0):
    """True when the cross-station reference has collapsed below what the catalog says the item is worth.

    When every bid on an item is a 2-3 cr scavenger bid, the cash-weighted median (and the oracle)
    rates it at 2 cr with LOW risk; 338 items with a catalog base value of 50+ sat under 10 cr
    (forensic 8.3). Collapsed = catalog >= min_catalog and fair below max(abs_fair, max_ratio x
    catalog), or no fair at all. Without a catalog value (0) nothing can be told: False.
    Pure helper; callers decide what to do (see catalog_floor).
    """
    try:
        cv = float(catalog_value or 0.0)
    except (TypeError, ValueError):
        return False
    if cv < float(min_catalog):
        return False
    fp = _fair_of(fair_info_or_value)
    return fp <= 0.0 or fp < max(float(abs_fair), cv * float(max_ratio))


def catalog_floor(catalog_value, ext_ask_ref, max_ask_catalog_mult=2.0):
    """Sell floor for an item whose reference collapsed: max(0.5 x outside ask ref, 0.5 x catalog value).

    ext_ask_ref must be the OUTSIDE ask consensus (our own listings excluded). When a catalog value
    exists, the ask term is bounded at max_ask_catalog_mult x catalog, so two free joke asks cannot
    lift the floor above the catalog value and freeze the desk. Returns 0 when neither is known.
    """
    try:
        cv = max(0.0, float(catalog_value or 0.0))
        ar = max(0.0, float(ext_ask_ref or 0.0))
    except (TypeError, ValueError):
        return 0
    if cv > 0.0 and ar > cv * float(max_ask_catalog_mult or 2.0):
        ar = cv * float(max_ask_catalog_mult or 2.0)
    f = max(0.5 * ar, 0.5 * cv)
    return max(2, int(round(f))) if f > 0.0 else 0


def cash_weighted_median(pairs, cap_cash_per_station=500000.0, ask_ref=0.0, ask_stns=0):
    """Compute Cash-Weighted Median from [(price, qty), ...] with per-station cash cap.

    Immune to BOTH directions of market manipulation:
      - Pump spoofs (e.g. 701 cr x 6 = 4,206 cr vs 10 cr x 8,172 = 81,720 cr, or 1-hub fake bid+ask):
        thin unconfirmed top spike winsorized unless confirmed by >=2 independent ask hubs + cash.
      - Scavenger-bot walls (2-3 cr walls on ores AND 25-35 cr scavenger walls on 500-10,000 cr
        T3/T4 components like power_core / capital_armor_plate): dynamically stripped whenever
        real cash-backed demand (>=2,000 cr, confirmed by >=2 ask hubs or >=2 bid hubs) trades >=8x higher.
    """
    clean = [(float(p), int(q)) for p, q in (pairs or ()) if float(p or 0) > 0 and int(q or 0) > 0]
    if not clean:
        return 0.0
    clean.sort(key=lambda x: x[0])
    ar = float(ask_ref or 0.0)
    eff_ask_stns = int(ask_stns) if int(ask_stns or 0) > 0 else (2 if ar > 0.0 else 0)
    # 1. Drop <=3 cr trash-scavenger bids whenever meaningful >=10 cr external demand exists
    real_hi = [(p, q) for p, q in clean if p >= 10.0]
    if real_hi:
        real_cash = sum(p * q for p, q in real_hi)
        real_qty = sum(q for _, q in real_hi)
        if (len(real_hi) >= 2 and real_qty >= 20) or (real_cash >= 15000.0 and real_qty >= 20):
            clean = [pq for pq in clean if pq[0] > 3.0] or clean
    # 2. Drop 2-60 cr high-ticket scavenger-bot walls (e.g. 25-50 cr bots on 300-10,000 cr components)
    #    Confirmed either by >=3 independent ask hubs (free-market supply consensus, even for q=1 bids)
    #    OR by >=2 independent hubs + cash-backed real bids (>=2,000 cr cash).
    ask_consensus = (ar >= 250.0 and eff_ask_stns >= 3)
    hi_comp = [
        (p, q) for p, q in clean
        if p >= 80.0 and (
            ((p * q) >= 1000.0 and (ar <= 0.0 or p <= ar * (3.0 if ask_consensus else 2.0)))
            or (ask_consensus and (p * q) >= 200.0 and ar * 0.18 <= p <= ar * 3.0)
        )
    ]
    if hi_comp:
        hi_cash = sum(p * q for p, q in hi_comp)
        max_hi = max(p for p, _ in hi_comp)
        scav_cut = min(60.0, max_hi * 0.15)
        low_rows = [pq for pq in clean if pq[0] <= scav_cut]
        # Never strip deep non-scavenger commodity walls (5-20 cr ores/gases with >=100k cr cash and >=5x hi_cash)
        comm_rows = [pq for pq in low_rows if 5.0 <= pq[0] <= 20.0]
        comm_cash = sum(p * q for p, q in comm_rows)
        commodity_deep = (len(comm_rows) >= 1 and comm_cash >= max(50000.0, hi_cash * 5.0))
        deep_ask_ok = (ask_consensus and ar * 0.18 <= max_hi <= ar * 3.0 and hi_cash >= 300.0)
        multi_ask_ok = (ar > 0.0 and eff_ask_stns >= 2 and ar * 0.35 <= max_hi <= ar * 1.60 and hi_cash >= 2000.0)
        multi_bid_ok = (len(hi_comp) >= 2 and hi_cash >= 2000.0 and (ar <= 0.0 or max_hi <= ar * (3.0 if ask_consensus else 2.0)))
        if not commodity_deep and (deep_ask_ok or multi_ask_ok or multi_bid_ok):
            filtered = [pq for pq in clean if pq[0] > scav_cut]
            if filtered:
                clean = filtered
    # 3. Winsorize thin extreme top outlier unless confirmed by >=2 independent ask hubs + cash
    while len(clean) >= 3:
        tot_c = sum(min(p * q, cap_cash_per_station) for p, q in clean)
        top_p, top_q = clean[-1]
        top_c = min(top_p * top_q, cap_cash_per_station)
        ask_ok = (ar > 0.0 and eff_ask_stns >= 2 and ar * 0.35 <= top_p <= ar * 1.50 and (top_p * top_q) >= 2000.0)
        if not ask_ok and tot_c > 0 and (top_q <= 6 or top_c <= tot_c * 0.08) and top_p > clean[-2][0] * 2.5:
            clean = clean[:-1]
        else:
            break
    if len(clean) == 2:
        # Guard 2-station book against 1 tiny extreme spoof (e.g. 701 x 6 vs 10 x 8172)
        p0, q0 = clean[0]
        p1, q1 = clean[1]
        c0 = min(p0 * q0, cap_cash_per_station)
        c1 = min(p1 * q1, cap_cash_per_station)
        ask_ok2 = (ar > 0.0 and eff_ask_stns >= 2 and ar * 0.35 <= p1 <= ar * 1.50 and (p1 * q1) >= 2000.0)
        if not ask_ok2 and (q1 <= 6 or c1 < (c0 + c1) * 0.08) and p1 > p0 * 2.5:
            clean = [clean[0]]
    weights = [(p, min(p * q, cap_cash_per_station)) for p, q in clean]
    tot_w = sum(w for _, w in weights)
    half = tot_w / 2.0
    acc = 0.0
    for p, w in weights:
        acc += w
        if acc >= half:
            return float(p)
    return float(weights[-1][0])


def volume_weighted_median(pairs):
    """Compute exact Volume-Weighted Median from [(price, qty), ...] with price > 0, qty > 0.

    Naturally immune to extreme single-station spoofs (e.g., 1 station bidding 795 cr x 40
    when real deep stations bid 7-11 cr x 200,000 -> VWM = 7.0 cr!).
    """
    clean = [(float(p), int(q)) for p, q in (pairs or ()) if float(p or 0) > 0 and int(q or 0) > 0]
    if not clean:
        return 0.0
    clean.sort(key=lambda x: x[0])
    # Winsorize thin extreme top outlier if >= 3 independent price levels exist and top has <= 5% of volume
    if len(clean) >= 3:
        tot_v = sum(q for _, q in clean)
        if tot_v > 0 and clean[-1][1] <= max(5, int(tot_v * 0.05)) and clean[-1][0] > clean[-2][0] * 2.5:
            clean = clean[:-1]
    tot = sum(q for _, q in clean)
    half = tot / 2.0
    acc = 0.0
    for p, q in clean:
        acc += q
        if acc >= half:
            return float(p)
    return float(clean[-1][0])


def compute_book_vwm_map(books_rows, cltv_buy_keys=None, min_bid=2.0, min_qty=5, max_age_s=21600.0, now_t=None, cltv_buy_qty=None, cltv_sell_prices=None):
    """Build {item: {vwm, stations, total_qty, min_bid, max_bid, median_station_bid}} from book rows.

    Excludes CLTV's own open buy orders (by net quantity when cltv_buy_qty is provided, or full station
    exclusion for legacy set callers) so our own bots never poison price discovery while preserving
    external mega buy-walls at shared stations.
    cltv_sell_prices ({(base, item): [price, ...]}, see load_cltv_sell_prices) drops a station's top
    ask from the ask consensus when it is our own listing (same base and item, price within 1 cr).
    """
    now_t = time.time() if now_t is None else float(now_t)
    cltv_qmap = dict(cltv_buy_qty) if isinstance(cltv_buy_qty, dict) else (dict(cltv_buy_keys) if isinstance(cltv_buy_keys, dict) else None)
    cltv_set = set(cltv_buy_keys or ()) if cltv_qmap is None else set()
    own_asks = cltv_sell_prices if isinstance(cltv_sell_prices, dict) else {}
    grouped = {}
    asks_by_item = {}
    fresh_rows = []
    for r in books_rows or []:
        if not isinstance(r, dict):
            continue
        b_id = str(r.get("base") or "")
        iid = str(r.get("item") or "")
        if not iid:
            continue
        t = float(r.get("t") or 0)
        if t > 0 and (now_t - t) > max_age_s:
            continue
        fresh_rows.append((b_id, iid, r))
        ap = float(r.get("ask") or 0)
        aq = int(r.get("ask_qty") or 0)
        if ap > 0 and aq >= 1 and own_asks and _is_own_ask(own_asks.get((b_id, iid)), ap):
            # Our own Bursar listing is not outside supply: it must not set ask_ref (W17)
            continue
        if ap > 0 and aq >= 1:
            prev_a = asks_by_item.setdefault(iid, {}).get(b_id)
            if prev_a is None or ap < prev_a:
                asks_by_item[iid][b_id] = ap

    # Precompute multi-hub competitive supply floor: 2nd-lowest ask across independent stations
    # (immune to BOTH 1-station lowball spoof asks AND dead-hub joke asks on cheap ores!)
    ask_consensus_ref = {}
    for iid, amap in asks_by_item.items():
        alist = sorted(amap.values())
        n_a = len(alist)
        if n_a >= 2:
            ask_consensus_ref[iid] = (float(alist[1]), n_a)

    for b_id, iid, r in fresh_rows:
        bp = float(r.get("bid") or 0)
        bq = int(r.get("bid_qty") or 0)
        if cltv_qmap is not None and b_id:
            bq = max(0, bq - int(cltv_qmap.get((b_id, iid), 0)))
        elif b_id and (b_id, iid) in cltv_set:
            continue
        if bp < min_bid:
            continue
        _aref, _astns = ask_consensus_ref.get(iid, (0.0, 0))
        _ask_confirmed_unit = (
            bq >= 1 and bp >= 200.0 and _astns >= 3 and _aref >= 250.0
            and (_aref * 0.18 <= bp <= _aref * 3.0)
        )
        # Keep min_qty guard for low-unit items, while allowing cash-backed or >=3-hub ask-confirmed buyers
        if bq < min_qty and (bq < 1 or ((bp * bq) < 1000.0 and not _ask_confirmed_unit)):
            continue
        grouped.setdefault(iid, []).append((b_id, bp, bq))

    out = {}
    for iid, rows in grouped.items():
        # Per-station max external bid (avoids double counting)
        by_st = {}
        for b_id, bp, bq in rows:
            prev = by_st.get(b_id)
            if prev is None or bp > prev[0]:
                by_st[b_id] = (bp, bq)
        pairs = list(by_st.values())
        ask_map = asks_by_item.get(iid) or {}
        ask_list = sorted(ask_map.values())
        ask_stns = len(ask_list)
        if ask_stns >= 2:
            ask_ref = float(ask_list[1])
        elif ask_stns == 1:
            # Allow a single deep ask hub ONLY if it is a different station from the top bid hub (blocks same-hub self-cross spoofs)
            _a_base, _a_val = next(iter(ask_map.items()))
            _top_bid_bases = {b for b, (bp, _) in by_st.items() if bp >= 80.0}
            ask_ref = float(_a_val) if (_a_base not in _top_bid_bases) else 0.0
            if ask_ref > 0.0:
                ask_stns = 2
        else:
            ask_ref = 0.0
        vwm = cash_weighted_median(pairs, ask_ref=ask_ref, ask_stns=ask_stns)
        prices = sorted(p for p, _ in pairs)
        st_med = prices[len(prices) // 2]
        fair_vwm = vwm
        # Count ONLY real-tier stations (35%..250% of vwm) so 2-cr scavenger bots never inflate station
        # quorum, and a spoof bid the estimator already rejected (100,000 x 1) adds no cash, quorum or
        # liquidity tier either (W7).
        real_pairs = [(p, q) for p, q in pairs if vwm * REAL_PAIR_LO <= p <= vwm * REAL_PAIR_HI] or pairs
        out[iid] = {
            "vwm": round(float(fair_vwm), 2),
            "raw_vwm": round(float(vwm), 2),
            "station_median": round(float(st_med), 2),
            "ask_median": round(float(ask_ref), 2),
            "ask_stations": ask_stns,
            "stations": len(real_pairs),
            "total_qty": sum(q for _, q in real_pairs),
            "total_cash": round(sum(float(p) * float(q) for p, q in real_pairs), 2),
            "min_bid": round(prices[0], 2),
            "max_bid": round(prices[-1], 2),
        }
    return out


def update_price_oracle(data_dir, vwm_map, now_t=None, luld_pct_per_h=0.25, min_write_interval_s=60.0):
    """Update rolling LULD TWAP/EWMA oracle (`data/fleet/price_oracle.json`) and return robust fair prices.

    Free-market adaptive with NO static price cap:
      - Genuine sustained price shifts move smoothly up to +/- 25%/h (3x in 5h, 200x in 24h!).
      - Sudden 1-station flash-pumps (e.g. 11 cr -> 795 cr in 2m) are strictly clamped by the LULD band!
    """
    now_t = time.time() if now_t is None else float(now_t)
    fdir = Path(data_dir) / "fleet"
    fdir.mkdir(parents=True, exist_ok=True)
    lock_p = fdir / "price_oracle.lock"
    oracle_p = fdir / "price_oracle.json"

    with open(lock_p, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            doc = _read_json(oracle_p, {})
            items = doc.get("items") if isinstance(doc, dict) and isinstance(doc.get("items"), dict) else {}
            last_w = float(doc.get("updated_at") or 0) if isinstance(doc, dict) else 0.0
            changed = False
            result = {}
            all_iids = set(items.keys()) | set((vwm_map or {}).keys())
            for iid in all_iids:
                obs = (vwm_map or {}).get(iid)
                prev = items.get(iid) if isinstance(items.get(iid), dict) else None
                if obs and float(obs.get("vwm") or 0) > 0:
                    obs_p = float(obs["vwm"])
                    st_n = int(obs.get("stations") or 1)
                    tot_q = int(obs.get("total_qty") or 0)
                    if prev and float(prev.get("twap") or 0) > 0:
                        prev_p = float(prev["twap"])
                        dt_h = min(6.0, max(0.05, (now_t - float(prev.get("t") or now_t)) / 3600.0))
                        obs_ask = float(obs.get("ask_median") or 0.0)
                        obs_ask_stns = int(obs.get("ask_stations") or 0)
                        obs_cash = float(obs.get("total_cash") or (obs_p * tot_q))
                        # Escape hatch when recovering from a previously scavenger-poisoned TWAP (2-65 cr) on confirmed real demand
                        _scav_heal = (
                            prev_p <= 65.0 and obs_p >= prev_p * 3.0 and (
                                (obs_cash >= 5000.0 and (st_n >= 2 or (obs_ask > 0.0 and obs_ask_stns >= 2 and obs_ask * 0.35 <= obs_p <= obs_ask * 1.50)))
                                or (obs_ask >= 250.0 and obs_ask_stns >= 3 and obs_ask * 0.18 <= obs_p <= obs_ask * 3.0 and obs_cash >= 300.0)
                            )
                        )
                        if _scav_heal or (prev_p <= 4.0 and obs_p >= 12.0 and (st_n >= 2 or tot_q >= 200)) or (obs_p >= prev_p * 2.0 and st_n >= 4 and tot_q >= 500):
                            new_twap = obs_p
                        else:
                            # Require multi-station quorum OR deep liquidity (>=100 units) to move TWAP sharply upward
                            eff_luld = luld_pct_per_h if (st_n >= 2 or tot_q >= 100) else (luld_pct_per_h * 0.4)
                            hi = prev_p * ((1.0 + eff_luld) ** dt_h)
                            lo = prev_p * (max(0.2, 1.0 - eff_luld) ** dt_h)
                            clamped = max(lo, min(hi, obs_p))
                            alpha = min(0.60, max(0.10, 0.45 * dt_h))
                            new_twap = (1.0 - alpha) * prev_p + alpha * clamped
                    else:
                        # Single-station thin-book bootstrap haircut prevents 1-unit spoofs seeding 100% fair price
                        if st_n <= 1 and tot_q < 10:
                            new_twap = obs_p * 0.50
                        elif st_n <= 1 and tot_q < 25:
                            new_twap = obs_p * 0.75
                        else:
                            new_twap = obs_p
                    tot_cash = round(float(obs.get("total_cash") or (obs_p * tot_q)), 2)
                    obs_ask_v = round(float(obs.get("ask_median") or 0.0), 2)
                    obs_ask_n = int(obs.get("ask_stations") or 0)
                    if st_n <= 1:
                        spoof_risk = "LOW" if tot_q >= 50 else ("SINGLE_HUB" if (tot_q >= 10 or tot_cash >= 5000.0) else "THIN")
                    elif tot_q < 10 and tot_cash < 10000.0:
                        spoof_risk = "THIN"
                    else:
                        spoof_risk = "LOW"
                    if st_n >= 4 and tot_cash >= 50000.0:
                        liq_tier = "DEEP"
                    elif st_n >= 2 and tot_cash >= 5000.0:
                        liq_tier = "NORMAL"
                    elif st_n <= 1 and (tot_q >= 10 or tot_cash >= 5000.0):
                        liq_tier = "SINGLE_HUB"
                    else:
                        liq_tier = "THIN"
                    rec = {
                        "twap": round(new_twap, 2),
                        "vwm": round(obs_p, 2),
                        "ask_ref": obs_ask_v,
                        "ask_stations": obs_ask_n,
                        "stations": st_n,
                        "total_qty": tot_q,
                        "total_cash": tot_cash,
                        "spoof_risk": spoof_risk,
                        "liquidity_tier": liq_tier,
                        "t": int(now_t),
                    }
                    # Fair price: symmetric two-sided LULD-collared band [0.70x, 1.35x] around TWAP
                    # Prevents BOTH upward pump spikes AND downward 2-cr scavenger collapses when real bids momentarily clear!
                    fair_p = max(new_twap * 0.70, min(obs_p, new_twap * 1.35)) if new_twap > 0 else obs_p
                    rec["fair_price"] = round(fair_p, 2)
                    items[iid] = rec
                    result[iid] = rec
                    changed = True
                elif prev and float(prev.get("twap") or 0) > 0:
                    # Keep historical TWAP anchor alive for up to 48h even if books momentarily go quiet
                    if (now_t - float(prev.get("t") or 0)) <= 48.0 * 3600.0:
                        rec = dict(prev)
                        rec["fair_price"] = round(float(prev["twap"]), 2)
                        result[iid] = rec
            if changed and (now_t - last_w >= min_write_interval_s or not oracle_p.is_file()):
                _write_json(oracle_p, {"updated_at": int(now_t), "items": items})
            return result
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def load_fair_price_map(data_dir, db_path=None, now_t=None, exclude_own_asks=True):
    """Convenience loader: read fresh (<6h) external books from read.db, update LULD oracle, return {item: rec}.

    exclude_own_asks (default True): our own open sell orders (fleet/bursar_sells.json, or the store's
    cltv_sell_orders mirror when the file is missing) are kept out of the ask consensus (W17).
    """
    now_t = time.time() if now_t is None else float(now_t)
    db = Path(db_path) if db_path else (Path(data_dir) / "store" / "read.db")
    cltv_qty = load_cltv_buy_qty(data_dir, now_t=now_t)
    own_asks = load_cltv_sell_prices(data_dir, now_t=now_t) if exclude_own_asks else {}
    rows = []
    if db.is_file():
        con = None
        try:
            try:
                import worldcache as _wc
                con = _wc.ro_db(db, timeout=3.0)
            except Exception:
                con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=3.0)
            tbls = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "books" in tbls:
                cols = {r[1] for r in con.execute("PRAGMA table_info(books)").fetchall()}
                bcol = "base" if "base" in cols else ("station" if "station" in cols else "''")
                t_sel = "COALESCE(t, 0)" if "t" in cols else "0"
                t_where = " AND t >= ?" if "t" in cols else ""
                params = (now_t - 6.0 * 3600.0,) if "t" in cols else ()
                has_ask = "ask" in cols and "ask_qty" in cols
                ask_sel = "COALESCE(ask,0), COALESCE(ask_qty,0)" if has_ask else "0, 0"
                q = "SELECT %s, item, COALESCE(bid,0), COALESCE(bid_qty,0), %s, %s FROM books WHERE ((bid >= 2 AND (bid_qty >= 5 OR bid * bid_qty >= 1000 OR (bid >= 200 AND bid_qty >= 1))) OR (%s))%s" % (
                    bcol, ask_sel, t_sel, "ask > 0 AND ask_qty >= 1" if has_ask else "0", t_where
                )
                for b_id, iid, bp, bq, ap, aq, ts in con.execute(q, params):
                    rows.append({"base": str(b_id or ""), "item": str(iid or ""), "bid": float(bp or 0), "bid_qty": int(bq or 0), "ask": float(ap or 0), "ask_qty": int(aq or 0), "t": float(ts or 0)})
            if exclude_own_asks and not own_asks and "cltv_sell_orders" in tbls:
                own_asks = _cltv_sell_prices_from_db(con, now_t=now_t)
        except sqlite3.Error:
            pass
        finally:
            if con is not None:
                con.close()
    vwm_map = compute_book_vwm_map(rows, cltv_buy_qty=cltv_qty, now_t=now_t, cltv_sell_prices=own_asks)
    return update_price_oracle(data_dir, vwm_map, now_t=now_t)


def safe_buy_ceiling(iid, local_bid, local_ask, fair_val, max_ratio=0.90, max_fair_mult=1.25, catalog_value=0.0):
    """Return manipulation-resistant max buy price for `iid` (0 = refuse suspicious/unanchored book).

    Defenses:
      - Bait-Ask Detector: if local_ask > 3.0x fair_val, ignore local_ask completely!
      - Decoy-Ask Detector (W13): a local ask under 0.35x fair_val (1 unit at 1 cr on a 100 cr item)
        is ignored too, so it can no longer round the ceiling to 0 and stop all buying.
      - LULD Fair-Value Collar: cap buy ceiling at max(5, int(fair_val * max_fair_mult)).
      - Unanchored Thin-Book Gate: if fair_val == 0 (no multi-unit external bids anywhere),
        ONLY allow buying if local market is a tight two-sided book (local_bid > 0 and local_ask <= local_bid * 2.5).
        A lone local bid is no anchor (W16: 1 unit bid at 10,000 used to give 10,500): it is refused
        unless the caller passes catalog_value, which then caps every unanchored ceiling at
        catalog_value * max_fair_mult. catalog_value=0 (default) keeps the conservative refusal.
    """
    lb = float(local_bid or 0.0)
    la = float(local_ask or 0.0)
    fv = float(fair_val or 0.0)
    cv = float(catalog_value or 0.0)
    if fv > 0.0:
        fair_cap = max(5, int(round(fv * max_fair_mult)))
        # Decoy-Ask trap: ask is < 0.35x fair value -> not a price we could cap to (W13)
        if la > 0.0 and la < fv * DECOY_ASK_FAIR_RATIO:
            la = 0.0
        # Bait-Ask trap: ask is > 3x fair value -> ignore ask completely!
        if la > 0.0 and la <= fv * 3.0:
            ask_cap = max(1, int(la * max_ratio))
            return max(0, min(ask_cap, fair_cap))
        return fair_cap
    anchor_cap = max(1, int(round(cv * max_fair_mult))) if cv > 0.0 else 0
    # No cross-station fair_val anchor: require tight two-sided local spread (blocks 1,000 cr solo bait asks!)
    if lb > 0.0 and la > 0.0 and la <= lb * 2.5:
        c = max(1, min(int(la * max_ratio), int(lb * 1.15)))
        return min(c, anchor_cap) if anchor_cap else c
    if lb > 0.0 and la <= 0.0:
        # One-sided bid-only book: only a catalog anchor makes it buyable (W16)
        return max(1, min(int(lb * 1.05), anchor_cap)) if anchor_cap else 0
    return 0


def read_price_oracle(data_dir, max_age_s=86400.0, now_t=None):
    """Read-only, zero-write loader of data/fleet/price_oracle.json -> {item: rec}.

    Safe for read-only HUD/analytics (accounting.py) and fast parallel planners (mine_net, hunt_net,
    craft_net, routemaker) without opening SQLite or writing to disk; bursar.py keeps price_oracle.json fresh.
    """
    if not data_dir:
        return {}
    op = Path(data_dir) / "fleet" / "price_oracle.json"
    if not op.is_file():
        return {}
    try:
        import worldcache as _wc_mg
        doc = _wc_mg.read_json_cached(op, {}, ttl_s=30.0)
    except Exception:
        doc = _read_json(op, {})
    items = (doc.get("items") or {}) if isinstance(doc, dict) else {}
    if not isinstance(items, dict):
        return {}
    now_f = time.time() if now_t is None else float(now_t)
    out = {}
    for iid, rec in items.items():
        if not isinstance(rec, dict):
            continue
        ts = float(rec.get("t") or doc.get("updated_at") or 0.0)
        if ts > 0.0 and max_age_s > 0.0 and (now_f - ts) > float(max_age_s):
            continue
        fp = float(rec.get("fair_price") or rec.get("twap") or rec.get("vwm") or 0.0)
        if fp > 0.0:
            r2 = dict(rec)
            r2["fair_price"] = fp
            out[str(iid)] = r2
    return out


def guarded_bid_price(iid, spot_bid, fair_map, max_mult=1.50, catalog_value=0.0, fail_closed=False):
    """Cap any raw spot/station bid using the manipulation-resistant VWM+LULD fair price oracle.

    Used by the farming planners (mine_net, hunt_net, craft_net) and station_pnl so a single-station
    spoof spike (e.g. 78,350 cr lumen_honey_cake or 670 cr silicon_ore) NEVER hijacks
    miners/hunters/crafters or inflates valuations, while genuine regional premiums up to `max_mult`
    (default 1.50x) remain fully actionable.

    Item missing from fair_map (W11): with catalog_value > 0 the bid is capped at
    max(catalog_value * max_mult, catalog_value + 2); the same catalog cap replaces a collapsed penny
    fair (reference_collapsed). Without a catalog value the legacy pass-through stays the default,
    because these planners would otherwise go blind to every item the oracle has not rated yet;
    fail_closed=True returns 0.0 instead.
    """
    sb = float(spot_bid or 0.0)
    if sb <= 0.0:
        return sb
    cv = float(catalog_value or 0.0)
    mm = float(max_mult or 1.50)
    rec = fair_map.get(str(iid or "")) if isinstance(fair_map, dict) else None
    fp = float((rec.get("fair_price") or 0.0) if isinstance(rec, dict) else (rec or 0.0)) if rec else 0.0
    if fp > 0.0 and not (cv > 0.0 and reference_collapsed(fp, cv)):
        return min(sb, max(fp * mm, fp + 2.0))
    if cv > 0.0:
        return min(sb, max(cv * mm, cv + 2.0))
    if fail_closed:
        return 0.0
    return sb


def safe_sell_floor(iid, local_bid, local_ask, fair_val, min_ratio=0.65, fair_floor_ratio=0.72,
                    catalog_value=0.0, max_ask_fair_mult=2.0, max_local_fair_mult=1.15):
    """Return manipulation-resistant minimum sell price for `iid` (defends against lowball-ask/dump-spoof traps!).

    Reverse scam defense:
      Suppose quantum_silk has galactic fair_val = 2,100 cr, and a rival bot lists 1 unit at
      ask = 100 cr alongside a 80 cr bid (or 0 ask + 10 cr bid) hoping our Bursar undercuts to
      99 cr or instant-dumps into 80 cr!
      safe_sell_floor anchors the minimum acceptable sell price to >= max(local_ref * min_ratio, fair_val * 0.72),
      so our Bursars & Haulers NEVER get tricked into selling valuable goods for 10-50% of true value!

    Joke-ask freeze defense (W12): one free unit asked at 10,000 on a 100 cr item used to lift the
    floor to 4,550 so the desk never sold. With a trusted fair (>= 10 cr) a local ask above
    max_ask_fair_mult x fair is ignored and the local floor is capped at max_local_fair_mult x fair.
    A fair is NOT trusted when catalog_value is given and reference_collapsed(fair, catalog) holds
    (every bid a 2-3 cr scavenger bid): then the local ask keeps propping the floor as before.
    The fair floor (fair_floor_ratio x fair) applies from 3 cr (W9 ii).
    """
    lb = float(local_bid or 0.0)
    la = float(local_ask or 0.0)
    fv = float(fair_val or 0.0)
    cv = float(catalog_value or 0.0)
    trusted = fv >= TRUSTED_FAIR_MIN and not (cv > 0.0 and reference_collapsed(fv, cv))
    if trusted and la > fv * float(max_ask_fair_mult or 2.0):
        la = 0.0
    if lb > 0.0 and la > 0.0:
        local_ref = min(la, max(lb, la * 0.70))
    elif lb > 0.0:
        local_ref = lb
    elif la > 0.0:
        local_ref = la
    elif fv > 0.0:
        local_ref = fv
    else:
        return 0
    local_floor = max(2, int(round(local_ref * float(min_ratio or 0.65))))
    if trusted:
        local_floor = min(local_floor, max(2, int(round(fv * float(max_local_fair_mult or 1.15)))))
    if fv >= FAIR_FLOOR_MIN:
        fair_floor = max(2, int(round(fv * float(fair_floor_ratio or 0.72))))
        return max(local_floor, fair_floor)
    return local_floor


def is_mirage_arbitrage_trap(iid, buy_ask, sell_bid, fair_info, max_ask_fair_mult=1.45):
    """True when an arbitrage opportunity looks like an EVE-style Margin/Mirage Bait Scam.

    Classic scam: scammer lists a 10 cr item at 500 cr ask and posts a fake 800 cr buy wall
    that they cancel while the victim hauler is in transit.
    Defense (W11 i-ii): the origin overpay test stands alone, whatever the destination bid says:
    REJECT when buy_ask > max(max_ask_fair_mult * fair_price, fair_price + 3 cr). The old
    AND-gate (ask > max(25, 2.2x fair) AND bid > 3x fair) passed a 2.15x brick and a 4.8x
    sub-25 cr ore; it is fully covered by the test above. The destination-bid side is not
    tightened here: damaged NPC stations legitimately bid up to 10x for repair materials (W14).
    """
    ask_p = float(buy_ask or 0.0)
    bid_p = float(sell_bid or 0.0)
    if not isinstance(fair_info, dict):
        fair_p = float(fair_info or 0.0)
    else:
        fair_p = float(fair_info.get("fair_price") or fair_info.get("twap") or fair_info.get("vwm") or 0.0)
    if fair_p <= 0.0:
        # Unknown/unanchored exotic item with extreme spread (>= 4x) is high-risk mirage bait
        return ask_p >= 200.0 and bid_p >= ask_p * 4.0
    return ask_p > max(fair_p * float(max_ask_fair_mult or 1.45), fair_p + CHEAP_TOL_CR)


def glosten_milgrom_spread_floor(fair_info):
    """Return minimum required round-trip gross margin fraction by liquidity tier (Glosten-Milgrom 1985).

    Thin/single-hub books suffer higher informed-trader adverse selection and therefore require wider spreads;
    deep multi-hub books support tighter spreads for high-velocity inventory turnover.
    """
    if not isinstance(fair_info, dict):
        return 0.30
    tier = str(fair_info.get("liquidity_tier") or "").upper()
    if not tier:
        st_n = int(fair_info.get("stations") or 0)
        tot_cash = float(fair_info.get("total_cash") or 0.0)
        if st_n >= 4 and tot_cash >= 50000.0:
            tier = "DEEP"
        elif st_n >= 2 and tot_cash >= 5000.0:
            tier = "NORMAL"
        elif st_n == 1 and tot_cash >= 5000.0:
            tier = "SINGLE_HUB"
        else:
            tier = "THIN"
    return {"DEEP": 0.16, "NORMAL": 0.22, "SINGLE_HUB": 0.30, "THIN": 0.40}.get(tier, 0.30)


def as_ask_price(local_ask, local_bid, fair_info, inv_ratio=1.0, floor_p=2, undercut_cr=1, max_fair_mult=1.85):
    """Avellaneda-Stoikov (2008) inventory-skewed ask pricing for thin multi-hub order books.

    Returns (target_ask: int, should_hit_bid: bool):
      - Low inventory (inv_ratio <= 0.5): firm ask up to max_fair_mult * ref_anchor (patient markup).
      - Normal inventory (0.5 < inv_ratio <= 1.5): smoothly tightens ask ceiling from ~1.70x -> 1.18x.
      - Heavy/Surplus inventory (inv_ratio > 1.5): skews ask aggressively toward 1.02x-1.12x fair_price
        to accelerate cash conversion, and sets should_hit_bid=True if local_bid >= max(floor_p, 0.85 * fair_price).
    """
    la = float(local_ask or 0.0)
    lb = float(local_bid or 0.0)
    fl = max(2, int(round(float(floor_p or 2))))
    uc = max(1, int(undercut_cr or 1))
    if isinstance(fair_info, dict):
        fp = float(fair_info.get("fair_price") or fair_info.get("twap") or fair_info.get("vwm") or 0.0)
        ask_ref = float(fair_info.get("ask_ref") or 0.0)
        ask_stns = int(fair_info.get("ask_stations") or 0)
    else:
        fp = float(fair_info or 0.0)
        ask_ref = 0.0
        ask_stns = 0
    ir = max(0.0, min(5.0, float(inv_ratio or 0.0)))
    # Multi-hub ask consensus prevents underpricing high-ticket components when bid depth is thin
    ref_anchor = max(fp, ask_ref) if (ask_stns >= 3 and ask_ref > 0.0) else fp
    if ref_anchor <= 0.0:
        base_ask = max(fl, int(la) - uc) if la > 0.0 else max(fl, int(round(lb * 1.15)) if lb > 0.0 else fl)
        return base_ask, False

    # Smooth piecewise-linear Avellaneda-Stoikov ask-ceiling multiplier by inventory pressure
    hi_m = max(1.25, float(max_fair_mult or 1.85))
    if ir <= 0.5:
        mult = hi_m
    elif ir <= 1.5:
        mult = hi_m - (ir - 0.5) * (hi_m - 1.18)
    else:
        mult = max(1.02, 1.18 - min(1.5, ir - 1.5) * 0.10)

    # Heavy inventory uses bid-anchored fair_price ceiling when available to force rapid cash conversion
    skew_anchor = fp if (ir >= 1.5 and fp >= 10.0) else ref_anchor
    as_cap = max(fl, int(round(skew_anchor * mult)))
    if la > 0.0:
        raw_target = max(fl, int(la) - uc)
        target_p = max(fl, min(raw_target, as_cap))
    else:
        target_p = as_cap

    # Hit live external bid immediately on heavy surplus if bid is fair (>= 0.85x fair_price and >= floor_p)
    should_hit = bool(
        ir >= 1.5 and lb > 0.0 and fp >= 10.0
        and lb >= max(fl, int(round(fp * 0.85)))
    )
    return max(fl, int(target_p)), should_hit


def safe_buy_ask_cap(iid, ask_price, fair_info, max_mult=1.80, catalog_value=0.0, fair_mult=3.0, unanchored_ok=True):
    """Return True when `ask_price` is NOT a 'Buyout and Triple' cornered ask spike.

    Used by fit_net.py before buying modules from public station asks (haul.py and craft_net.py
    do not call it).
    Caps are multiplicative with a 3 cr tolerance for sub-10 cr goods (W8: the old flat +250/+500 cr
    cushions allowed 20x fair on cheap goods), first anchor that applies:
      1. ask consensus (>= 3 outside ask hubs): ask_ref * max_mult
      2. a real bid-side fair (>= 3 cr, not collapsed against catalog_value): fair * fair_mult
      3. catalog_value > 0: catalog_value * 2
      4. a penny/collapsed fair with 2 ask hubs (modules whose only bids are 2 cr scavengers):
         ask_ref * max_mult
      5. a penny fair and nothing else: fair * fair_mult (fails closed)
    With no record at all (fair_info None or empty) nothing is known: unanchored_ok decides
    (default True keeps fit_net able to buy unrated modules, which it bounds by its own policy
    max_price; pass catalog_value or unanchored_ok=False to fail closed).
    """
    ap = float(ask_price or 0.0)
    if ap <= 0.0:
        return False
    if not isinstance(fair_info, dict):
        fp = float(fair_info or 0.0)
        ask_ref = 0.0
        ask_stns = 0
    else:
        fp = float(fair_info.get("fair_price") or fair_info.get("twap") or fair_info.get("vwm") or 0.0)
        ask_ref = float(fair_info.get("ask_ref") or 0.0)
        ask_stns = int(fair_info.get("ask_stations") or 0)
    cv = float(catalog_value or 0.0)
    mm = float(max_mult or 1.80)

    def _cap(ref, mult):
        return max(ref * mult, ref + CHEAP_TOL_CR)

    if ask_stns >= 3 and ask_ref > 0.0:
        return ap <= _cap(ask_ref, mm)
    penny = (reference_collapsed(fp, cv) if cv > 0.0 else fp < PENNY_FAIR)
    if fp > 0.0 and not penny:
        return ap <= _cap(fp, float(fair_mult or 3.0))
    if cv > 0.0:
        return ap <= _cap(cv, 2.0)
    if ask_stns >= 2 and ask_ref > 0.0:
        return ap <= _cap(ask_ref, mm)
    if fp > 0.0:
        return ap <= _cap(fp, float(fair_mult or 3.0))
    return bool(unanchored_ok)

load_fair_price_map_readonly = read_price_oracle
