#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
from pressure_mix import pressure_gain  # noqa: E402
from trigger_mode import BINARY, LINEAR, UNDECIDED, TriggerModeSelector  # noqa: E402


def press_cycle(sel, t, hold_ms=30):
    """0 -> 255 -> 0 with a stable hold on each side; returns next time."""
    for _ in range(3):
        sel.gain(t, 0)
        t += 1
    for _ in range(hold_ms):
        sel.gain(t, 255)
        t += 1
    for _ in range(hold_ms):
        sel.gain(t, 0)
        t += 1
    return t


class Undecided(unittest.TestCase):
    def test_starts_undecided_and_uses_linear_ramp(self):
        sel = TriggerModeSelector()
        self.assertEqual(sel.mode, UNDECIDED)
        self.assertAlmostEqual(sel.gain(0, 200), pressure_gain(200))

    def test_clean_presses_switch_to_binary_after_required_count(self):
        sel = TriggerModeSelector(binary_presses_required=3)
        t = 0
        for i in range(2):
            t = press_cycle(sel, t)
            self.assertEqual(sel.mode, UNDECIDED, 'press %d' % (i + 1))
        t = press_cycle(sel, t)
        self.assertEqual(sel.mode, BINARY)


class Binary(unittest.TestCase):
    def test_binary_output_is_gate_output_not_ramp(self):
        sel = TriggerModeSelector(binary_presses_required=1, debounce_ms=0.0)
        t = press_cycle(sel, 0)
        self.assertEqual(sel.mode, BINARY)
        # The linear ramp drops to 0 the moment travel falls to 0. The binary gate
        # accepts the release at t+10 and starts the tail at 1.0, then decays, so
        # a value strictly between 0 and 1 at t+20 proves the binary path is in use.
        sel.gain(t, 255)
        self.assertEqual(sel.gain(t + 10, 0), 1.0)
        tail = sel.gain(t + 20, 0)
        self.assertTrue(0.0 < tail < 1.0, tail)


class Linear(unittest.TestCase):
    def test_intermediate_value_selects_linear_and_sticks(self):
        sel = TriggerModeSelector(binary_presses_required=1)
        sel.gain(0, 0)
        sel.gain(1, 100)
        self.assertEqual(sel.mode, LINEAR)
        t = 2
        for _ in range(5):
            t = press_cycle(sel, t)
        self.assertEqual(sel.mode, LINEAR)

    def test_linear_gain_matches_ramp(self):
        sel = TriggerModeSelector(binary_presses_required=1)
        sel.gain(0, 0)
        self.assertAlmostEqual(sel.gain(1, 100), pressure_gain(100))

    def test_reset_returns_to_undecided(self):
        sel = TriggerModeSelector(binary_presses_required=1)
        sel.gain(0, 0)
        sel.gain(1, 100)
        sel.reset()
        self.assertEqual(sel.mode, UNDECIDED)
        self.assertEqual(sel.clean_presses, 0)


class PairGains(unittest.TestCase):
    def test_each_side_keeps_its_own_mode(self):
        from trigger_mode import pair_gains
        left = TriggerModeSelector(binary_presses_required=1, debounce_ms=0.0)
        right = TriggerModeSelector(binary_presses_required=1, debounce_ms=0.0)
        left.gain(0, 0)
        left.gain(1, 255)                         # clean press: left becomes binary
        right.gain(0, 0)
        right.gain(1, 100)                        # intermediate value: right becomes linear
        left_gain, right_gain = pair_gains(left, right, 2.0, 255, 100)
        self.assertEqual(left.mode, BINARY)
        self.assertEqual(right.mode, LINEAR)
        self.assertAlmostEqual(right_gain, pressure_gain(100))


class Validation(unittest.TestCase):
    def test_rejects_bad_required_count(self):
        for bad in (0, 1001, True, 2.0):
            with self.assertRaises(ValueError):
                TriggerModeSelector(binary_presses_required=bad)

    def test_rejects_bad_travel(self):
        sel = TriggerModeSelector()
        for bad in (-1, 256, 1.0, None):
            with self.assertRaises(ValueError):
                sel.observe(bad)


if __name__ == '__main__':
    unittest.main()
