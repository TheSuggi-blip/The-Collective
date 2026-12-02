#!/usr/bin/env python3
"""Unit tests for the analysis-only fleet oracle toolkit: oracle.py, fleet_digest.py, whatif.py, strategist.py."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "game" / "fleet"))
import fleet_digest  # noqa: E402
import oracle  # noqa: E402
import strategist  # noqa: E402
import whatif  # noqa: E402


def _snapshot(data):
    fl = {"realized_rev_h": 300000.0, "paid_fuel_h": 100000.0, "other_cogs_h": 120000.0, "station_upkeep_h": 20000.0,
          "core_ebit_h": 60000.0, "core_ebit_par_h": 200000.0, "core_margin_pct": 20.0, "total_ships": 100, "idle_ships": 3,
          "network_rev_h": 20000.0, "galaxy_median_min": 15.0, "stranded_zero_fuel": 1, "bunker_avg_pct": 60.0, "supply_sla_pct": 99.0}
    wings = [
        {"id": "3E", "name": "Ice", "division": "Mining", "ships": 20, "working": 20, "idle": 0, "fuel_h": 5000.0, "rof": 50.0,
         "health_pct": 150, "status": "APEX", "kpis": [{"k": "Value / h", "v": "+500,000 cr/h"}]},
        {"id": "4B", "name": "Bulk Trade", "division": "Trade", "ships": 10, "working": 8, "idle": 2, "fuel_h": 4000.0, "rof": 1.0,
         "health_pct": 60, "status": "WARN", "kpis": [{"k": "Revenue / h", "v": "+4,000 cr/h"}]},
        {"id": "7B", "name": "Surveyors", "division": "Intel", "ships": 25, "working": 25, "idle": 0, "fuel_h": 9000.0, "rof": None,
         "health_pct": 110, "status": "OUTPERFORM", "kpis": [{"k": "Galaxy Fresh", "v": "16.8m med"}]},
    ]
    divs = [{"division": "Mining", "ships": 20, "idle": 0, "accrual_op_h": 500000.0, "recurring_cash_h": -5000.0, "fuel_roi": 50, "status": "APEX"}]
    goals = [{"id": "SG-MARGIN", "title": "Op Margin", "value": "20%", "target": "50%", "sub": "", "pct": 40, "status": "ALARM"}]
    (data / "fleet").mkdir(parents=True, exist_ok=True)
    (data / "fleet" / "kpi_snapshot.json").write_text(json.dumps({"updated_at": time.time(), "standing_goals": goals,
                                                                  "windows": {"6h": {"fleet": fl, "wings": wings, "divisions": divs}}}), encoding="ascii")
    (data / "fleet" / "kpi_signals.json").write_text(json.dumps({"updated_at": time.time(), "fleet_idle_pct": 3.0}), encoding="ascii")
    (data / ".secrets").mkdir(parents=True, exist_ok=True)
    (data / ".secrets" / "gemini_api_key").write_text("test-key", encoding="ascii")


class OracleTests(unittest.TestCase):
    def test_validate_questions_rejects_bad_shapes(self):
        with self.assertRaises(oracle.OracleError):
            oracle.validate_questions({"q": {"type": "choice", "instructions": "x", "criteria": {"only": "one"}}})
        with self.assertRaises(oracle.OracleError):
            oracle.validate_questions({"q": {"type": "noul", "instructions": ""}})
        oracle.validate_questions({"q": {"type": "score", "instructions": "x", "criteria": ["a", "b", "c"]}})

    def test_decide_counts_usage_and_never_logs_key(self):
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            _snapshot(data)
            seen = {}

            def post(url, body, key, timeout):
                seen["key"], seen["url"] = key, url
                return 200, {"answers": {"q": {"type": "noul", "noul": 0.9, "confidence": 0.9}}, "usage": {"total_input_tokens": 42}}
            ans = oracle.decide("hello", {"q": {"type": "noul", "instructions": "Is it hello?"}}, data_dir=data, post=post, tag="t")
            self.assertAlmostEqual(ans["q"]["noul"], 0.9)
            self.assertTrue(seen["url"].endswith("/decisions"))
            _, u = oracle.usage_today(data)
            self.assertEqual(u["input_tokens"], 42)
            self.assertNotIn("test-key", (data / "oracle" / "audit.jsonl").read_text(encoding="ascii"))

    def test_generate_falls_back_when_model_has_no_quota(self):
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            _snapshot(data)
            calls = []

            def post(url, body, key, timeout):
                calls.append(url)
                if "bad-model" in url:
                    return 429, {"error": {"message": "Quota exceeded limit: 0"}}
                return 200, {"candidates": [{"content": {"parts": [{"text": "{\"ok\": true}"}]}}], "usageMetadata": {"promptTokenCount": 5}}
            pol = dict(oracle.DEFAULT_POLICY, generative_models=["bad-model", "good-model"], backoff_s=0)
            out, model = oracle.generate("x", data_dir=data, policy=pol, post=post)
            self.assertEqual(out, {"ok": True})
            self.assertEqual(model, "good-model")
            self.assertEqual(sum(1 for c in calls if "bad-model" in c), 1)

    def test_daily_cap_blocks_calls(self):
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            _snapshot(data)
            pol = dict(oracle.DEFAULT_POLICY, daily_input_token_cap=10)
            with self.assertRaises(oracle.OracleError):
                oracle.decide("x" * 400, {"q": {"type": "noul", "instructions": "?"}}, data_dir=data, policy=pol,
                              post=lambda *a: (200, {"answers": {}}))


class DigestWhatifTests(unittest.TestCase):
    def test_digest_computes_gaps_in_code(self):
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            _snapshot(data)
            d = fleet_digest.build(data, "6h")
            n = d["numbers"]
            self.assertEqual(n["ebit_gap_to_target_margin_h"], 90000)
            self.assertEqual(n["margin_gap_pts"], 30.0)
            self.assertIn("BELOW target by 30.0 points", d["text"])
            self.assertIn("accrual far exceeds cash", d["text"])
            w = {x["id"]: x for x in n["wings"]}
            self.assertEqual(w["3E"]["value_per_ship_h"], 25000.0)
            self.assertIsNone(w["7B"]["value_h"])

    def test_whatif_fuel_and_shift_math(self):
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            _snapshot(data)
            n = fleet_digest.build(data, "6h")["numbers"]
            r = whatif.scenario(n, [("fuel_cut_pct", "25")])
            self.assertEqual(r["delta_ebit_h"], 25000)
            self.assertEqual(r["baseline"]["core_ebit_h"], 60000)
            r2 = whatif.scenario(n, [("shift", "4B:3E:2")])
            realization = 300000.0 / 504000.0
            expected = round(2 * (25000.0 * whatif.SHIFT_DIMINISHING - 400.0) * realization)
            self.assertEqual(r2["delta_ebit_h"], expected)
            rows = whatif.standard_levers(n)
            self.assertTrue(rows and rows[0]["delta_ebit_h"] >= rows[-1]["delta_ebit_h"])


class StrategistTests(unittest.TestCase):
    def test_run_verifies_and_ranks_without_network(self):
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            _snapshot(data)
            good = {"title": "Sell more ice output", "division": "Mining", "lever_type": "pricing", "target_file": None,
                    "target_key": None, "proposed_value": None, "shift": {"from": "4B", "to": "3E", "ships": 2},
                    "change": "c", "mechanism": "m", "expected_effect": "e", "evidence": ["accrual far exceeds cash"], "risks": "r", "trial": "t"}
            bad = dict(good, title="Tune ghost knob", target_file="game/nope-policy.json", target_key="x", proposed_value=1, shift=None)

            def gen(prompt, **kw):
                self.assertIn("FLEET DIGEST", prompt)
                return {"hypotheses": [good, bad]}, "fake-flash"

            def dec(text, questions, **kw):
                ans = {}
                for k, q in questions.items():
                    if q["type"] == "score":
                        ans[k] = {"type": "score", "score": 3.0, "confidence": 0.7, "legend": {str(i): l for i, l in enumerate(strategist.IMPACT_LEVELS)}}
                    elif q["type"] == "noul":
                        ans[k] = {"type": "noul", "noul": 0.8 if k.endswith("evidence") else 0.1}
                    else:
                        ans[k] = {"type": "choice", "choice": "days"}
                return ans
            rep = strategist.run(data, "6h", n=2, samples=1, gen=gen, dec=dec)
            hy = rep["hypotheses"]
            self.assertEqual(hy[0]["title"], "Sell more ice output")
            self.assertEqual(hy[1]["verify_status"], "rejected")
            self.assertEqual(hy[1]["priority"], 0.0)
            self.assertIn("whatif", hy[0])
            jp, mp = strategist.save(rep, data)
            self.assertTrue(jp.exists() and mp.exists())

    def test_merge_samples_counts_support(self):
        m = strategist.merge_samples([[{"title": "Raise ice sell volume"}], [{"title": "Raise ice sell volume now"}, {"title": "Cut upkeep"}]])
        self.assertEqual(len(m), 2)
        self.assertEqual(m[0]["support"], 2)
        m2 = strategist.merge_samples([[{"title": "Move hunters to ice", "shift": {"from": "2A-2B", "to": "3E", "ships": 8}}],
                                       [{"title": "Reallocate eight fighters", "shift": {"from": "2A", "to": "3E", "ships": 6}}]])
        self.assertEqual(len(m2), 1)
        self.assertEqual(m2[0]["support"], 2)

    def test_wing_half_id_resolves_to_combined_wing(self):
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            _snapshot(data)
            n = fleet_digest.build(data, "6h")["numbers"]
            self.assertEqual(whatif._wing(n, "3e")["id"], "3E")
            self.assertIsNone(whatif._wing(n, "9Z"))


if __name__ == "__main__":
    unittest.main()
