#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
from binary_trigger_gate import BinaryTriggerGate  # noqa: E402


def run(gate, samples, step_ms=1.0, start=0.0):
    out = []
    t = start
    for travel in samples:
        out.append(gate.step(t, travel))
        t += step_ms
    return out


class Press(unittest.TestCase):
    def test_gain_is_one_after_debounced_press(self):
        g = BinaryTriggerGate(press_threshold=128, debounce_ms=10.0, release_ms=150.0)
        out = run(g, [0] * 5 + [255] * 30)
        self.assertEqual(out[4], 0.0)
        self.assertEqual(out[-1], 1.0)

    def test_short_glitch_below_debounce_is_ignored(self):
        g = BinaryTriggerGate(press_threshold=128, debounce_ms=10.0)
        out = run(g, [0] * 5 + [255] * 5 + [0] * 5)
        self.assertTrue(all(v == 0.0 for v in out))

    def test_threshold_is_inclusive(self):
        g = BinaryTriggerGate(press_threshold=128, debounce_ms=0.0)
        self.assertEqual(g.step(0, 128), 1.0)
        g2 = BinaryTriggerGate(press_threshold=128, debounce_ms=0.0)
        self.assertEqual(g2.step(0, 127), 0.0)


class Release(unittest.TestCase):
    def test_tail_decays_monotonically_to_zero_at_release_ms(self):
        g = BinaryTriggerGate(press_threshold=128, debounce_ms=0.0, release_ms=100.0)
        g.step(0, 255)
        g.step(1, 0)                          # release accepted at t=1
        vals = [g.step(t, 0) for t in range(1, 111)]
        self.assertAlmostEqual(vals[0], 1.0)
        for a, b in zip(vals, vals[1:]):
            self.assertLessEqual(b, a)
        self.assertLess(vals[50], 0.5)        # tail is still present mid-way
        self.assertEqual(vals[-1], 0.0)       # t=110 is past the 100 ms tail
        self.assertEqual(g.step(1 + 100, 0), 0.0)

    def test_tail_is_continuous_with_pressed_gain(self):
        g = BinaryTriggerGate(press_threshold=128, debounce_ms=0.0, release_ms=50.0)
        self.assertEqual(g.step(0, 255), 1.0)
        self.assertAlmostEqual(g.step(1, 0), 1.0)   # release accepted, no jump

    def test_zero_release_cuts_immediately(self):
        g = BinaryTriggerGate(press_threshold=128, debounce_ms=0.0, release_ms=0.0)
        g.step(0, 255)
        self.assertEqual(g.step(1, 0), 0.0)

    def test_repress_during_tail_returns_to_full(self):
        g = BinaryTriggerGate(press_threshold=128, debounce_ms=0.0, release_ms=100.0)
        g.step(0, 255)
        g.step(1, 0)
        self.assertLess(g.step(20, 0), 1.0)
        self.assertEqual(g.step(21, 255), 1.0)
        self.assertEqual(g.step(200, 255), 1.0)


class Validation(unittest.TestCase):
    def test_rejects_bad_threshold(self):
        for bad in (-1, 256, 1.5, True):
            with self.assertRaises(ValueError):
                BinaryTriggerGate(press_threshold=bad)

    def test_rejects_bad_timing(self):
        with self.assertRaises(ValueError):
            BinaryTriggerGate(debounce_ms=-1)
        with self.assertRaises(ValueError):
            BinaryTriggerGate(release_ms=1001)
        with self.assertRaises(ValueError):
            BinaryTriggerGate(release_ms=math.inf)

    def test_rejects_bad_travel(self):
        g = BinaryTriggerGate()
        for bad in (-1, 256, 0.5, True, None):
            with self.assertRaises(ValueError):
                g.step(0, bad)


if __name__ == '__main__':
    unittest.main()
