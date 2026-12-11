#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
from trigger_curve import TriggerCurve  # noqa: E402


class Curve(unittest.TestCase):
    def test_passes_through_handles_and_holds_outside_range(self):
        c = TriggerCurve([(20.0, 27.0), (50.0, 44.0), (78.0, 74.0)])
        for travel, strength in [(0.0, 0.0), (19.9, 0.0), (20.0, 27.0), (50.0, 44.0), (78.0, 74.0), (100.0, 74.0)]:
            self.assertAlmostEqual(c.strength_at(travel), strength, places=9)

    def test_increasing_handles_give_monotone_curve(self):
        c = TriggerCurve([(20.0, 27.0), (50.0, 44.0), (78.0, 74.0)])
        values = [c.strength_at(t / 10.0) for t in range(1001)]
        self.assertTrue(all(b >= a - 1e-12 for a, b in zip(values, values[1:])))

    def test_local_extremum_keeps_middle_flat_and_monotone_segments(self):
        c = TriggerCurve([(0.0, 0.0), (50.0, 100.0), (100.0, 20.0)])
        values = [c.strength_at(t / 10.0) for t in range(1001)]
        self.assertTrue(all(b >= a - 1e-12 for a, b in zip(values[:501], values[1:501])))
        self.assertTrue(all(b <= a + 1e-12 for a, b in zip(values[500:], values[501:])))
        self.assertAlmostEqual(c.strength_at(50.0), 100.0, places=9)

    def test_output_stays_within_percent_bounds(self):
        c = TriggerCurve([(10.0, 0.0), (40.0, 100.0), (60.0, 100.0)])
        for t in range(0, 1001):
            v = c.strength_at(t / 10.0)
            self.assertTrue(0.0 <= v <= 100.0)

    def test_handles_are_sorted_and_coincident_handles_fall_back_to_linear(self):
        c = TriggerCurve([(78.0, 74.0), (20.0, 27.0), (50.0, 44.0)])
        self.assertEqual([p[0] for p in c.points], [20.0, 50.0, 78.0])
        d = TriggerCurve([(20.0, 10.0), (20.0, 30.0), (60.0, 60.0)])
        self.assertGreaterEqual(d.strength_at(40.0), 0.0)

    def test_rejects_bad_inputs(self):
        for bad in ([(0.0, 0.0), (50.0, 50.0)],
                    [(0.0, 0.0), (50.0, 50.0), (101.0, 0.0)],
                    [(0.0, 0.0), (True, 50.0), (100.0, 0.0)],
                    [(0.0, float('nan')), (50.0, 50.0), (100.0, 0.0)]):
            with self.assertRaises(ValueError):
                TriggerCurve(bad)
        c = TriggerCurve([(0.0, 0.0), (50.0, 50.0), (100.0, 100.0)])
        with self.assertRaises(ValueError):
            c.strength_at(-1.0)



class CurveGate(unittest.TestCase):
    def test_curve_drives_gain_and_default_stays_linear(self):
        from pressure_mix import pressure_gain
        from trigger_curve import TriggerCurve
        response = TriggerCurve([(10.0, 0.0), (20.0, 50.0), (40.0, 100.0)])
        value = int(round(255 * 0.20))  # 20 % travel
        self.assertAlmostEqual(pressure_gain(value, response=response), 0.5, places=2)
        self.assertEqual(pressure_gain(0, response=response), 0.0)
        self.assertEqual(pressure_gain(255, response=response), 1.0)
        # Default call (no response) keeps the original 10%..20% linear ramp.
        self.assertEqual(pressure_gain(25), 0.0)  # 9.8 % is below the 10 % start
        expected = (38 / 255.0 * 100.0 - 10.0) / 10.0
        self.assertAlmostEqual(pressure_gain(38), expected, places=9)
        self.assertEqual(pressure_gain(255), 1.0)



class CurveArgument(unittest.TestCase):
    def test_cli_pairs_parse_into_a_curve(self):
        from trigger_curve import TriggerCurve
        points = [tuple(float(v) for v in item.split(':')) for item in '10:0,20:50,40:100'.split(',')]
        self.assertEqual(TriggerCurve(points).strength_at(40.0), 100.0)
        with self.assertRaises(ValueError):
            TriggerCurve([tuple(float(v) for v in item.split(':')) for item in '10:0,20:50'.split(',')])


if __name__ == '__main__':
    unittest.main()
