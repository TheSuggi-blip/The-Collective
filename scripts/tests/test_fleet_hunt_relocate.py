#!/usr/bin/env python3
"""hunt_net: a relocation with a refuel stop reads the engine's answer as (ok, message), and never crashes on it.

From 2026-11-29 `_relocate_with_refuel` unpacked `ok, msg = _goal(...)` while `_goal` answers one bool: every hunter
sent to another ground with a refuel stop ended its run on `TypeError: cannot unpack non-iterable bool object`
(19 pilots' logs on 2026-12-02). `_goal_msg` answers the pair, `_goal` stays the bool.
Invented ids only; the gate is replaced by a recorder.

USAGE: python3 -B scripts/tests/test_fleet_hunt_relocate.py
"""
import ast
import inspect
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "game" / "fleet"))

import hunt_net  # noqa: E402


class GoalAnswerTests(unittest.TestCase):
    def setUp(self):
        self.real = hunt_net._gate_call
        self.answers = []
        self.calls = []

        def gate(method, path, body=None, timeout=20):
            self.calls.append((method, path))
            return self.answers.pop(0)
        hunt_net._gate_call = gate

    def tearDown(self):
        hunt_net._gate_call = self.real

    def test_a_refused_goal_answers_false_with_the_engines_words(self):
        self.answers = [(200, {"success": False, "error": "Insufficient fuel for the route: 12 of 40"})]
        ok, msg = hunt_net._goal_msg("test-hunter", "prepare-at-station", {"systemId": "s_x"})
        self.assertFalse(ok)
        self.assertIn("insufficient fuel", msg.lower())

    def test_an_engine_error_and_a_bad_status_answer_false_with_a_message(self):
        self.answers = [(200, {"error": "account is busy"}), (502, None)]
        self.assertEqual(hunt_net._goal_msg("test-hunter", "go-to-poi", {}), (False, "account is busy"))
        ok, msg = hunt_net._goal_msg("test-hunter", "go-to-poi", {})
        self.assertFalse(ok)
        self.assertIn("502", msg)

    def test_a_goal_carried_out_answers_true(self):
        self.answers = [(200, {"success": True})]
        self.assertEqual(hunt_net._goal_msg("test-hunter", "go-to-poi", {})[0], True)
        self.answers = [(201, {"goal": "accepted"}), (200, {"hasExecutingGoal": False})]
        self.assertEqual(hunt_net._goal_msg("test-hunter", "go-to-poi", {}), (True, ""))

    def test_goal_stays_one_bool(self):
        self.answers = [(200, {"success": False, "error": "no"}), (200, {"success": True})]
        self.assertIs(hunt_net._goal("test-hunter", "go-to-poi", {}), False)
        self.assertIs(hunt_net._goal("test-hunter", "go-to-poi", {}), True)


class CallSiteTests(unittest.TestCase):
    def test_no_call_site_unpacks_the_bool(self):
        tree = ast.parse(inspect.getsource(hunt_net))
        unpacked = [n.lineno for n in ast.walk(tree)
                    if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Tuple)
                    and isinstance(n.value, ast.Call) and getattr(n.value.func, "id", "") == "_goal"]
        self.assertEqual(unpacked, [])
        pairs = [n for n in ast.walk(tree)
                 if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and getattr(n.value.func, "id", "") == "_goal_msg"]
        self.assertEqual(len(pairs), 3)
        for n in pairs:
            self.assertIsInstance(n.targets[0], ast.Tuple)


if __name__ == "__main__":
    unittest.main()
