# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from pressure_mix import apply, gains, pressure_gain, transfer


def pairs(left, right):
    return [(left, right)] * 8


class Gain(unittest.TestCase):
    def test_transfer_respects_each_side_and_release(self):
        for left, right in ((0, 0), (1, 0), (0, 1), (1, 1), (.2, .5)):
            with self.subTest(left=left, right=right):
                triggers, grips, duck = transfer(pairs(.03, .02), pairs(.1, .2), left, right)
                self.assertEqual(triggers, pairs(.03 * left, .02 * right))
                self.assertEqual(grips, pairs(0 if left else .1, 0 if right else .2))
                self.assertEqual(duck, 1)
        with self.assertRaises(ValueError):
            transfer(pairs(.03, .02), pairs(.1, .2), -1, 0)
    def test_reference_thresholds(self):
        self.assertEqual(pressure_gain(0), 0.0)
        self.assertEqual(pressure_gain(25), 0.0)          # 9.8%
        self.assertAlmostEqual(pressure_gain(26), 0.02, places=2)  # 10.2%
        self.assertAlmostEqual(pressure_gain(38), 0.49, places=2)  # 14.9%
        self.assertEqual(pressure_gain(51), 1.0)          # 20%
        self.assertEqual(pressure_gain(255), 1.0)

    def test_curve_and_custom_band(self):
        self.assertAlmostEqual(pressure_gain(38, curve=2.0), 0.24, places=2)
        self.assertEqual(pressure_gain(127, start_pct=0, full_pct=100), 127 / 255)
        with self.assertRaises(ValueError):
            pressure_gain(0, start_pct=20, full_pct=10)

    def test_gains_pairs_two_readings(self):
        self.assertEqual(gains(0, 255), (0.0, 1.0))
        self.assertEqual(gains(25, 51), (0.0, 1.0))

    def test_invalid_travel_and_curve(self):
        for value in (-1, 256, True, 1.0):
            with self.assertRaises(ValueError):
                pressure_gain(value)
        for curve in (0, -1, float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                pressure_gain(100, curve=curve)


class Apply(unittest.TestCase):
    def test_full_gain_ducks_grips_by_twenty_percent(self):
        trigger, grip, duck = apply(pairs(0.1, -0.1), pairs(0.05, -0.05), 1.0, 1.0)
        self.assertEqual(trigger, pairs(0.1, -0.1))
        self.assertAlmostEqual(duck, 0.8)
        self.assertAlmostEqual(grip[0][0], 0.04)
        self.assertAlmostEqual(grip[0][1], -0.04)

    def test_zero_gain_mutes_trigger_and_preserves_grips(self):
        trigger, grip, duck = apply(pairs(0.1, -0.1), pairs(0.05, -0.05), 0.0, 0.0)
        self.assertEqual(trigger, pairs(0.0, 0.0))
        self.assertEqual(duck, 1.0)
        self.assertEqual(grip, pairs(0.05, -0.05))

    def test_independent_sides(self):
        trigger, _, duck = apply(pairs(0.1, -0.1), pairs(0.05, -0.05), 1.0, 0.5)
        self.assertEqual(trigger[0], (0.1, -0.05))
        self.assertAlmostEqual(duck, 0.8)  # duck follows the stronger active side

    def test_validation(self):
        with self.assertRaises(ValueError):
            apply(pairs(0, 0)[:7], pairs(0, 0), 1, 1)
        for gain in (-0.1, 1.1, float('nan')):
            with self.assertRaises(ValueError):
                apply(pairs(0, 0), pairs(0, 0), gain, 1)
        with self.assertRaises(ValueError):
            apply(pairs(0, 0), pairs(0, 0), 1, 1, duck_pct=101)


if __name__ == '__main__':
    unittest.main()
