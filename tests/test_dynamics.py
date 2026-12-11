# SPDX-License-Identifier: GPL-3.0-or-later
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'reference/openflydigi'))
from dynamics import DynamicsStats, quantized_delta
from flydigi import gpa6


class QuantizeTests(unittest.TestCase):
    def test_quantized_delta_matches_gpa6(self):
        for sample in (0.0, 0.06, -0.06, 0.03, -0.03, 0.1, -0.1, 1.0, -1.0,
                       0.007, -0.004, 0.004, -0.007, 0.00001):
            self.assertEqual(quantized_delta(sample), gpa6.quantize(sample) - 128, sample)


class FrameStatsTests(unittest.TestCase):
    def test_grip_columns_are_counted_separately(self):
        stats = DynamicsStats()
        frame = gpa6.waveform([0.0] * 8, [0.06] * 8, [0.0] * 8, selector=3)
        stats.add_frame(frame, trigger_enabled=False)
        self.assertEqual(stats.grip.encoded, 16)
        self.assertEqual(stats.grip.quantized_zero, 8)  # right grip neutral
        self.assertEqual(stats.grip.levels, {0, 7})
        self.assertEqual((stats.grip.min_delta, stats.grip.max_delta), (0, 7))
        self.assertEqual(stats.trigger.encoded, 0)

    def test_trigger_column_counted_only_when_enabled(self):
        stats = DynamicsStats()
        frame = gpa6.waveform([0.06] * 8, [0.0] * 8, [0.0] * 8, enabled=(True, True, True), selector=2)
        stats.add_frame(frame, trigger_enabled=True)
        self.assertEqual(stats.trigger.encoded, 8)
        self.assertEqual(stats.trigger.quantized_zero, 0)
        self.assertEqual(stats.trigger.levels, {7})
        self.assertEqual(stats.grip.encoded, 16)

    def test_rejects_non_0x57_frame(self):
        stats = DynamicsStats()
        with self.assertRaises(ValueError):
            stats.add_frame(gpa6.frame(0x53), trigger_enabled=False)

    def test_crest_factor_distinguishes_sine_from_dc(self):
        dc = DynamicsStats(sample_cap=0.06)
        for _ in range(1000):
            dc.add_grip_float(0.06, 0.06)
        sine = DynamicsStats(sample_cap=0.06)
        for i in range(1000):
            value = 0.06 * math.sin(2 * math.pi * 80 * i / 1000)
            sine.add_grip_float(value, value)
        self.assertAlmostEqual(dc.grip.stats()['crest_factor_db'], 0.0, places=1)
        self.assertGreater(sine.grip.stats()['crest_factor_db'], 2.5)
        self.assertEqual(dc.grip.stats()['at_cap_ratio'], 1.0)
        self.assertLess(sine.grip.stats()['at_cap_ratio'], 0.1)

    def test_stats_reports_zero_ratio_and_levels(self):
        stats = DynamicsStats()
        frame = gpa6.waveform([0.0] * 8, [0.06] * 8, [0.03] * 8, selector=3)
        stats.add_frame(frame, trigger_enabled=False)
        summary = stats.stats()
        self.assertEqual(summary['grip']['encoded_samples'], 16)
        self.assertEqual(summary['grip']['quantized_zero'], 0)
        self.assertEqual(summary['grip']['levels_used'], 2)
        self.assertEqual(summary['grip']['min_delta'], 3)  # 0.03 -> +3
        self.assertEqual(summary['grip']['max_delta'], 7)
        self.assertEqual(summary['grip']['at_cap'], 0)

    def test_sample_cap_is_validated(self):
        for value in (True, 0, -0.1, float('nan')):
            with self.subTest(value=value), self.assertRaises(ValueError):
                DynamicsStats(sample_cap=value)


if __name__ == '__main__':
    unittest.main()


class QuantizeParity(unittest.TestCase):
    def test_callers_share_one_quantizer(self):
        import convert_haptic_pcm as c
        import haptic_gain_advice as h
        for k in range(-1200, 1201, 7):
            x = k / 1000
            self.assertEqual(h._quantized_delta(x), quantized_delta(max(-1.0, min(1.0, x))), x)
            self.assertEqual(c._quantized_delta(x), quantized_delta(max(-1.0, min(1.0, x))), x)

