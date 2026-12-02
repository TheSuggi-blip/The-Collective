#!/usr/bin/env python3
"""game/fleet/fills_log.py: one JSON line per fill of a sell or buy answer (the v2 envelope's structuredContent.details.fills,
game API contract SellResponse / BuyResponse), never an exception into the caller, safe for many threads and processes,
one UTC day in the live file and older days rotated into data/fleet/archive. On disposable data folders; no engine."""
import gzip
import importlib.util
import json
import multiprocessing
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "game" / "fleet"))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fills_log = _load("fills_log_test_mod", ROOT / "game" / "fleet" / "fills_log.py")

NOW = 1796180000.0          # 2026-12-02 UTC

SELL_ANSWER = {             # the documented shape: V2Response with V2GameState delta and the command result under details
    "result": "Sold 30 Crystal Melt for 1,620 credits.",
    "structuredContent": {
        "player": {"credits": 51620},
        "cargo": [],
        "details": {
            "action": "sell", "item": "Crystal Melt", "item_id": "crystal_melt", "quantity_sold": 30,
            "total_earned": 1620, "level_up": False,
            "fills": [
                {"price_each": 54, "quantity": 20, "subtotal": 1080, "counterparty": "BotStepper", "source": "order"},
                {"price_each": 54, "quantity": 10, "subtotal": 540, "counterparty": "Station Market"},
            ],
        },
    },
    "notifications": [],
    "session": {},
}

BUY_ANSWER = {
    "structuredContent": {
        "details": {
            "action": "buy", "item": "Fuel Cell", "item_id": "fuel_cell", "quantity": 12, "total_cost": 1212,
            "level_up": False, "unfilled": 0, "delivered_to_cargo": 12,
            "fills": [{"price_each": 101, "quantity": 12, "subtotal": 1212, "counterparty": "Grand Exchange"}],
        },
    },
}


def _rows(data):
    p = Path(data) / "fleet" / "fills.jsonl"
    if not p.is_file():
        return []
    return [json.loads(ln) for ln in p.read_text(encoding="ascii").splitlines() if ln.strip()]


def _proc_writer(data, tag, n):
    mod = _load("fills_log_proc_mod", ROOT / "game" / "fleet" / "fills_log.py")
    for k in range(n):
        mod.record(data, tag, "base_x", "crystal_melt", "sell", SELL_ANSWER, lane="proc", now_t=NOW + k)


class FillsLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fills-log-test-")
        self.data = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_documented_sell_and_buy_answers_write_one_line_per_fill(self):
        n = fills_log.record(self.data, "LSV Dredger", "node_alpha_processing_station", "crystal_melt", "sell", SELL_ANSWER,
                             ref={"fair": 597.0, "bid": 54, "ask": 540}, lane="liquidate_surplus", now_t=NOW)
        self.assertEqual(n, 2)
        self.assertEqual(fills_log.record(self.data, "LSV Dredger", "grand_exchange_station", "fuel_cell", "buy", BUY_ANSWER,
                                          ref={"ask": 101}, lane="hub_upkeep", now_t=NOW + 5), 1)
        rows = _rows(self.data)
        self.assertEqual(len(rows), 3)
        r0 = rows[0]
        for key in ("t", "pilot", "base", "item", "side", "price", "qty", "counterparty", "order_id", "lane", "ref_fair", "ref_bid", "ref_ask"):
            self.assertIn(key, r0)
        self.assertEqual((r0["side"], r0["price"], r0["qty"], r0["counterparty"], r0["ref_fair"], r0["ref_bid"]),
                         ("sell", 54, 20, "BotStepper", 597.0, 54))
        self.assertEqual((rows[1]["qty"], rows[1]["counterparty"], rows[1]["order_id"]), (10, "Station Market", None))
        self.assertEqual((rows[2]["side"], rows[2]["item"], rows[2]["price"], rows[2]["ref_ask"]), ("buy", "fuel_cell", 101, 101))
        # haul.py's body() hands over structuredContent alone: the same fills are found
        self.assertEqual(len(fills_log.rows_of("p", "b", "", "sell", SELL_ANSWER["structuredContent"], now_t=NOW)), 2)
        self.assertEqual(fills_log.rows_of("p", "b", "", "sell", SELL_ANSWER["structuredContent"], now_t=NOW)[0]["item"], "crystal_melt")
        # a result object instead of structuredContent, and a result given as JSON text
        self.assertEqual(len(fills_log.rows_of("p", "b", "x", "sell", {"result": SELL_ANSWER["structuredContent"]}, now_t=NOW)), 2)
        self.assertEqual(len(fills_log.rows_of("p", "b", "x", "sell", {"result": json.dumps(SELL_ANSWER["structuredContent"]["details"])}, now_t=NOW)), 2)
        text = (Path(self.data) / "fleet" / "fills.jsonl").read_bytes()
        text.decode("ascii")

    def test_empty_answers_write_nothing(self):
        for empty in ({}, None, [], "", {"structuredContent": {}}, {"structuredContent": {"details": {"fills": []}}},
                      {"error": {"code": "command_error", "message": "no buyers"}}):
            self.assertEqual(fills_log.record(self.data, "p", "b", "x", "sell", empty, now_t=NOW), 0)
        self.assertEqual(_rows(self.data), [])
        # a goal answers without fills: the caller's own measurement is written, marked as an estimate
        n = fills_log.record(self.data, "p", "b", "lead_shielding", "buy", {}, lane="arbitrage", now_t=NOW,
                             fallback={"qty": 30, "price": 101.5, "how": "goal_credits_delta"})
        self.assertEqual(n, 1)
        self.assertEqual((_rows(self.data)[0]["est"], _rows(self.data)[0]["qty"], _rows(self.data)[0]["price"]),
                         ("goal_credits_delta", 30, 101.5))
        # the fallback is ignored when the answer carries real fills
        self.assertEqual(fills_log.record(self.data, "p", "b", "x", "sell", SELL_ANSWER, now_t=NOW, fallback={"qty": 1, "price": 1}), 2)

    def test_malformed_answers_never_raise(self):
        bad = [
            {"structuredContent": {"details": {"fills": "not a list"}}},
            {"structuredContent": {"details": {"fills": [None, 7, "x", [], {"price_each": True, "quantity": 3},
                                                         {"price_each": 5, "quantity": -2}, {"price_each": "abc", "quantity": 1},
                                                         {"price_each": float("nan"), "quantity": 1}, {"quantity": 4},
                                                         {"price_each": "12", "quantity": "3", "counterparty": {"x": 1}}]}}},
            {"structuredContent": "garbage", "result": "{not json"},
            {"result": {"structuredContent": {"details": {"fills": [{"price_each": 9, "quantity": 2, "counterparty": "Z" * 500}]}}}},
            12345,
            object(),
        ]
        total = 0
        for b in bad:
            total += fills_log.record(self.data, "p", "b", "x", "sell", b, ref="not a dict", lane=None, now_t=NOW)
        rows = _rows(self.data)
        self.assertEqual(total, 2)
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[0]["price"], rows[0]["qty"]), (12.0, 3))           # numeric strings are read as numbers
        self.assertEqual(len(rows[1]["counterparty"]), 80)                        # game text is cut
        # an unwritable data folder: 0, no exception
        blocker = Path(self.data) / "file"
        blocker.write_text("x", encoding="ascii")
        self.assertEqual(fills_log.record(str(blocker), "p", "b", "x", "sell", SELL_ANSWER, now_t=NOW), 0)

    def test_two_threads_and_two_processes_write_at_once(self):
        def writer(tag, n):
            for k in range(n):
                fills_log.record(self.data, tag, "base_x", "crystal_melt", "sell", SELL_ANSWER, lane="thread", now_t=NOW + k)
        threads = [threading.Thread(target=writer, args=("A", 150)), threading.Thread(target=writer, args=("B", 150))]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        rows = _rows(self.data)
        self.assertEqual(len(rows), 600)
        self.assertEqual(sum(1 for r in rows if r["pilot"] == "A"), 300)
        ctx = multiprocessing.get_context("fork")
        procs = [ctx.Process(target=_proc_writer, args=(self.data, "P%d" % i, 100)) for i in range(2)]
        for pr in procs:
            pr.start()
        for pr in procs:
            pr.join(60)
            self.assertEqual(pr.exitcode, 0)
        rows = _rows(self.data)
        self.assertEqual(len(rows), 1000)
        self.assertEqual(sum(1 for r in rows if r["pilot"] in ("P0", "P1")), 400)

    def test_a_new_day_rotates_the_live_file_into_the_archive_and_old_archives_go(self):
        day1, day2 = NOW, NOW + 86400
        arch = Path(self.data) / "fleet" / "archive"
        arch.mkdir(parents=True)
        old = arch / "fills-2026-10-01.jsonl.gz"
        with gzip.open(old, "wt", encoding="ascii") as gz:
            gz.write("{}\n")
        keep_other = arch / "onetime-2026-10-01.jsonl.gz"
        keep_other.write_bytes(b"")
        fills_log.record(self.data, "p", "b", "x", "sell", SELL_ANSWER, now_t=day1)
        fills_log.record(self.data, "p", "b", "x", "sell", SELL_ANSWER, now_t=day1 + 60)
        self.assertEqual(len(_rows(self.data)), 4)
        fills_log.record(self.data, "p", "b", "x", "buy", BUY_ANSWER, now_t=day2)
        rows = _rows(self.data)
        self.assertEqual([r["side"] for r in rows], ["buy"])
        d1 = time.strftime("%Y-%m-%d", time.gmtime(day1))
        with gzip.open(arch / ("fills-%s.jsonl.gz" % d1), "rt", encoding="ascii") as gz:
            archived = [json.loads(ln) for ln in gz if ln.strip()]
        self.assertEqual(len(archived), 4)
        self.assertFalse(old.exists())                 # older than ARCHIVE_DAYS
        self.assertTrue(keep_other.exists())           # another log's archive is never touched

    def test_the_live_file_is_capped_in_size(self):
        saved = fills_log.MAX_BYTES
        try:
            fills_log.MAX_BYTES = 2000
            for k in range(40):
                fills_log.record(self.data, "p", "b", "x", "sell", SELL_ANSWER, now_t=NOW + k)
            size = os.stat(Path(self.data) / "fleet" / "fills.jsonl").st_size
            self.assertLess(size, 2000 + 1000)
            d1 = time.strftime("%Y-%m-%d", time.gmtime(NOW))
            with gzip.open(Path(self.data) / "fleet" / "archive" / ("fills-%s.jsonl.gz" % d1), "rt", encoding="ascii") as gz:
                archived = [ln for ln in gz if ln.strip()]
            self.assertEqual(len(archived) + len(_rows(self.data)), 80)
        finally:
            fills_log.MAX_BYTES = saved


if __name__ == "__main__":
    unittest.main()
