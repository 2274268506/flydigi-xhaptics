#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
from trigger_curve import TriggerCurve  # noqa: E402
from trigger_motor import TriggerMotor  # noqa: E402


def curve():
    return TriggerCurve([(20.0, 40.0), (50.0, 60.0), (80.0, 100.0)])


class Hold(unittest.TestCase):
    def test_follows_curve_while_pressed_and_tails_after_release(self):
        m = TriggerMotor(curve(), mode='hold', release_ms=100.0)
        self.assertAlmostEqual(m.step(0, 50.0), 0.60)
        self.assertAlmostEqual(m.step(10, 50.0), 0.60)
        self.assertAlmostEqual(m.step(20, 10.0), 0.60)     # released: tail begins
        self.assertAlmostEqual(m.step(60, 10.0), 0.60)     # still inside the 100 ms tail
        self.assertEqual(m.step(120, 10.0), 0.0)            # tail over

    def test_nothing_below_the_start_handle(self):
        m = TriggerMotor(curve(), mode='hold')
        self.assertEqual(m.step(0, 10.0), 0.0)


class Pulse(unittest.TestCase):
    def test_fires_once_at_end_handle_then_tails(self):
        m = TriggerMotor(curve(), mode='pulse', pulse_ms=100.0)
        self.assertAlmostEqual(m.step(0, 85.0), 1.0)        # reaches the end handle
        self.assertAlmostEqual(m.step(10, 90.0), 1.0)       # still in the tail, no re-fire
        self.assertEqual(m.step(120, 90.0), 0.0)            # tail over, stroke done
        self.assertEqual(m.stroke_done, True)

    def test_rearms_after_the_trigger_rests(self):
        m = TriggerMotor(curve(), mode='pulse', pulse_ms=0.0)
        m.step(0, 85.0)
        m.step(10, 0.0)                                       # rest clears the stroke
        self.assertFalse(m.stroke_done)
        self.assertAlmostEqual(m.step(20, 85.0), 1.0)

    def test_partial_press_never_fires(self):
        m = TriggerMotor(curve(), mode='pulse')
        for t in range(0, 500, 10):
            self.assertEqual(m.step(t, 50.0), 0.0)   # between the handles: silent in pulse mode
        self.assertFalse(m.stroke_done)


class Validation(unittest.TestCase):
    def test_rejects_bad_arguments(self):
        with self.assertRaises(ValueError):
            TriggerMotor('not a curve')
        with self.assertRaises(ValueError):
            TriggerMotor(curve(), mode='burst')
        with self.assertRaises(ValueError):
            TriggerMotor(curve(), release_ms=1500)
        with self.assertRaises(ValueError):
            TriggerMotor(curve(), pulse_ms=-1)
        m = TriggerMotor(curve())
        with self.assertRaises(ValueError):
            m.step(0, 101.0)


if __name__ == '__main__':
    unittest.main()
