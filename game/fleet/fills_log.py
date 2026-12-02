#!/usr/bin/env python3
"""fills_log.py -- one JSON line per exchange fill of our own market sells and buys, for transaction-cost analysis.

WHAT: record(data_dir, pilot, base, item, side, response_body, ...) takes the answer of a `sell` or `buy` command
      and appends one line per entry of its `fills` (structuredContent.details.fills in the v2 envelope: price_each,
      quantity, counterparty, source, subtotal; game API contract SellResponse / BuyResponse, read 2026-12-02) to
      data/fleet/fills.jsonl, with the reference prices the caller saw before it traded (ref_fair, ref_bid,
      ref_ask) and its lane. A command answered without fills (an error, an empty book) writes nothing. A command
      that cannot return fills (the engine goal `buy-items`) may pass `fallback` {qty, price, how}: one line marked
      `est` is written from what the caller measured (cargo and credits before and after).
WHY:  the forensic review of 2026-12-02 could not tell who trades against us: every `fills` array was thrown away.
      With this log each fill names its counterparty and its price against the fair and the book we saw.
RULES:
  - It never raises into the caller: any fault is swallowed and counted as 0 lines written.
  - Thread-safe and multi-process-safe: one process-wide lock (the module is imported once per process, also
    under runhost.py) and fcntl.flock on data/fleet/fills.lock around every append and rotation.
  - Size-bounded: the live file holds one UTC day; the first write of a new day (or a file past MAX_BYTES) moves
    its lines into data/fleet/archive/fills-YYYY-MM-DD.jsonl.gz (one file per day of the rows, as gate.py does
    for onetime.json) and archives older than ARCHIVE_DAYS are deleted.
  - Text from the game (counterparty, source) is data: kept as a JSON string, cut to 80 characters.

USAGE:
  import fills_log
  fills_log.record(data_dir, pilot, base, item, "sell", response_body, ref={"fair": 120.0, "bid": 110, "ask": 140}, lane="liquidate")

Stdlib only. ASCII only.
"""
import fcntl
import gzip
import json
import os
import threading
import time
from pathlib import Path

FILLS_NAME = "fills.jsonl"
LOCK_NAME = "fills.lock"
MAX_BYTES = 32 * 1024 * 1024
ARCHIVE_DAYS = 30
MAX_FILLS_PER_CALL = 500
_LOCK = threading.Lock()


def _num(v):
    """A finite number from an int, a float or a numeric string; None for anything else (bools too)."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        f = float(v)
    elif isinstance(v, str) and v.strip():
        try:
            f = float(v.strip())
        except ValueError:
            return None
    else:
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def _text(v, n=80):
    if v is None:
        return None
    s = v if isinstance(v, str) else str(v)
    return s[:n]


def details_of(resp):
    """The command result that holds `fills`, wherever the envelope put it (structuredContent.details, a bare
    structuredContent, a `result` object or JSON text, or the answer itself); None when there is none."""
    todo, seen = [resp], 0
    while todo and seen < 16:
        d = todo.pop(0)
        seen += 1
        if isinstance(d, str):
            s = d.strip()
            if s[:1] == "{" and len(s) < 400000:
                try:
                    d = json.loads(s)
                except ValueError:
                    continue
            else:
                continue
        if not isinstance(d, dict):
            continue
        if isinstance(d.get("fills"), list):
            return d
        for k in ("structuredContent", "details", "result", "data"):
            if k in d:
                todo.append(d.get(k))
    return None


def _ref(ref, key):
    if not isinstance(ref, dict):
        return None
    v = _num(ref.get(key))
    if v is None:
        v = _num(ref.get("ref_" + key))
    return round(v, 2) if v is not None and v > 0 else None


def rows_of(pilot, base, item, side, response_body, ref=None, lane="", now_t=None, fallback=None):
    """The lines record() would write, without writing them."""
    t = int(time.time() if now_t is None else float(now_t))
    det = details_of(response_body)
    common = {
        "t": t, "pilot": _text(pilot), "base": _text(base), "item": _text(item), "side": _text(side, 8),
        "lane": _text(lane, 40), "ref_fair": _ref(ref, "fair"), "ref_bid": _ref(ref, "bid"), "ref_ask": _ref(ref, "ask"),
    }
    if det is not None and not common["item"]:
        common["item"] = _text(det.get("item_id") or det.get("item"))
    out = []
    for f in (det.get("fills") if det is not None else [])[:MAX_FILLS_PER_CALL]:
        if not isinstance(f, dict):
            continue
        price = _num(f.get("price_each", f.get("price")))
        qty = _num(f.get("quantity", f.get("qty")))
        if price is None or qty is None or price < 0 or qty <= 0:
            continue
        row = dict(common)
        row.update({
            "price": round(price, 4), "qty": int(qty), "counterparty": _text(f.get("counterparty")),
            "order_id": _text(f.get("order_id")), "source": _text(f.get("source"), 40),
            "subtotal": _num(f.get("subtotal")),
        })
        out.append(row)
    if not out and isinstance(fallback, dict):
        price, qty = _num(fallback.get("price")), _num(fallback.get("qty"))
        if price is not None and qty is not None and price >= 0 and qty > 0:
            row = dict(common)
            row.update({"price": round(price, 4), "qty": int(qty), "counterparty": None, "order_id": None,
                        "source": None, "subtotal": None, "est": _text(fallback.get("how") or "caller", 40)})
            out.append(row)
    return out


def _day(t):
    return time.strftime("%Y-%m-%d", time.gmtime(float(t)))


def _rotate(fleet_dir, live, now_t):
    """Move every line of the live file into archive/fills-<day of its row>.jsonl.gz, empty it, prune old archives."""
    arch = fleet_dir / "archive"
    arch.mkdir(parents=True, exist_ok=True)
    by_day = {}
    try:
        fallback_day = _day(os.stat(live).st_mtime)
    except OSError:
        fallback_day = _day(now_t)
    with open(live, "r", encoding="ascii", errors="replace") as fh:
        for ln in fh:
            ln = ln.strip()
            if not ln:
                continue
            try:
                day = _day(json.loads(ln).get("t"))
            except (ValueError, TypeError, AttributeError, OverflowError):
                day = fallback_day
            by_day.setdefault(day, []).append(ln)
    for day, lines in sorted(by_day.items()):
        with gzip.open(arch / ("fills-%s.jsonl.gz" % day), "at", encoding="ascii") as gz:
            gz.write("\n".join(lines) + "\n")
    with open(live, "w", encoding="ascii"):
        pass
    cutoff = _day(now_t - ARCHIVE_DAYS * 86400)
    for fn in os.listdir(arch):
        if fn.startswith("fills-") and fn.endswith(".jsonl.gz") and len(fn) == 25 and fn[6:16] < cutoff:
            try:
                os.unlink(arch / fn)
            except OSError:
                pass


def _first_t(live):
    try:
        with open(live, "r", encoding="ascii", errors="replace") as fh:
            ln = fh.readline()
        return float(json.loads(ln).get("t")) if ln.strip() else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def record(data_dir, pilot, base, item, side, response_body, ref=None, lane="", now_t=None, fallback=None):
    """Append one line per fill of `response_body` to <data_dir>/fleet/fills.jsonl; the number of lines written.

    side: 'sell' or 'buy'. ref: {'fair': .., 'bid': .., 'ask': ..} as the caller saw them before the trade.
    fallback: {'qty': .., 'price': .., 'how': ..}, written (marked `est`) only when the answer holds no fill."""
    try:
        rows = rows_of(pilot, base, item, side, response_body, ref=ref, lane=lane, now_t=now_t, fallback=fallback)
        if not rows or not data_dir:
            return 0
        now_f = float(rows[0]["t"])
        blob = "".join(json.dumps(r, separators=(",", ":"), sort_keys=True) + "\n" for r in rows)
        fleet_dir = Path(data_dir) / "fleet"
        fleet_dir.mkdir(parents=True, exist_ok=True)
        live = fleet_dir / FILLS_NAME
        with _LOCK:
            with open(fleet_dir / LOCK_NAME, "a+", encoding="ascii") as lk:
                fcntl.flock(lk, fcntl.LOCK_EX)
                try:
                    try:
                        size = os.stat(live).st_size
                    except OSError:
                        size = 0
                    if size > 0:
                        t0 = _first_t(live)
                        if size >= MAX_BYTES or (t0 is not None and _day(t0) != _day(now_f)):
                            try:
                                _rotate(fleet_dir, live, now_f)
                            except OSError:
                                pass
                    with open(live, "a", encoding="ascii") as fh:
                        fh.write(blob)
                        fh.flush()
                finally:
                    fcntl.flock(lk, fcntl.LOCK_UN)
        return len(rows)
    except Exception:          # noqa: BLE001  a log line is never worth a failed trade
        return 0
