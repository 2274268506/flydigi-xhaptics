# SPDX-License-Identifier: GPL-3.0-or-later
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from duty_guard import DutyGuard


def _sine_samples(seconds, sample_rate, frequency, peak):
    return [(i / sample_rate, peak * math.sin(2 * math.pi * frequency * (i / sample_rate)))
            for i in range(round(seconds * sample_rate))]


class DutyGuardTests(unittest.TestCase):
    def test_below_threshold_is_unchanged(self):
        guard = DutyGuard(sample_cap=0.06, window_seconds=10, cooldown_seconds=5)
        for now in range(20):
            left, right = guard.apply(0.03, -0.03, now)
        self.assertEqual((left, right), (0.03, -0.03))
        self.assertEqual(guard.limited_reports, 0)

    def test_sustained_high_clamps_then_recovers(self):
        guard = DutyGuard(sample_cap=0.06, high=0.85, window_seconds=10, cooldown_seconds=5)
        # 0.06 is above the 0.051 threshold; below the 10 s window it is unchanged.
        for now in range(10):
            left, _ = guard.apply(0.06, 0.0, float(now))
        self.assertEqual(left, 0.06)
        # Exactly 10 s of sustained high trips the limiter.
        left, _ = guard.apply(0.06, 0.0, 10.0)
        self.assertAlmostEqual(left, 0.036)  # 0.06 * 0.60
        self.assertTrue(guard.stats()['limited_now'])
        # Still limited during cooldown.
        left, _ = guard.apply(0.06, 0.0, 14.9)
        self.assertAlmostEqual(left, 0.036)
        # After cooldown (10 + 5), recovers.
        left, _ = guard.apply(0.06, 0.0, 15.0)
        self.assertEqual(left, 0.06)
        self.assertFalse(guard.stats()['limited_now'])

    def test_drop_below_threshold_resets_window(self):
        guard = DutyGuard(sample_cap=0.06, window_seconds=10, cooldown_seconds=5)
        for now in range(9):
            guard.apply(0.06, 0.0, float(now))
        guard.apply(0.0, 0.0, 9.0)  # drop resets the sustained window
        for now in range(10, 16):
            guard.apply(0.06, 0.0, float(now))
        self.assertEqual(guard.limited_reports, 0)

    def test_independent_sides(self):
        guard = DutyGuard(sample_cap=0.06, window_seconds=10, cooldown_seconds=5)
        for now in range(11):
            left, right = guard.apply(0.06, 0.02, float(now))
        self.assertAlmostEqual(left, 0.036)
        self.assertEqual(right, 0.02)

    def test_validation(self):
        with self.assertRaises(ValueError):
            DutyGuard(sample_cap=0)
        with self.assertRaises(ValueError):
            DutyGuard(high=0)
        with self.assertRaises(ValueError):
            DutyGuard(window_seconds=0)
        with self.assertRaises(ValueError):
            DutyGuard(cooldown_seconds=0)
        with self.assertRaises(ValueError):
            DutyGuard(cap_ratio=1)
        with self.assertRaises(ValueError):
            DutyGuard(release_seconds=0)

    def test_full_scale_sine_trips_envelope_guard(self):
        # Regression: a full-scale 80 Hz sine must trip the sustained guard; the
        # old per-sample threshold was reset by every zero crossing and never did.
        guard = DutyGuard(sample_cap=0.06, window_seconds=10, cooldown_seconds=5)
        for now, value in _sine_samples(12, 1000, 80, 0.06):
            guard.apply(value, 0.0, now)
        self.assertGreater(guard.limited_reports, 0)
        self.assertTrue(guard.stats()['limited_now'])

    def test_low_amplitude_sine_does_not_trip(self):
        guard = DutyGuard(sample_cap=0.06, window_seconds=10, cooldown_seconds=5)
        for now, value in _sine_samples(12, 1000, 80, 0.03):
            guard.apply(value, 0.0, now)
        self.assertEqual(guard.limited_reports, 0)
        self.assertFalse(guard.stats()['limited_now'])

    def test_low_frequency_full_scale_sine_trips(self):
        guard = DutyGuard(sample_cap=0.06, window_seconds=10, cooldown_seconds=5)
        for now, value in _sine_samples(12, 1000, 20, 0.06):
            guard.apply(value, 0.0, now)
        self.assertGreater(guard.limited_reports, 0)

    def test_intermittent_bursts_with_gaps_do_not_trip(self):
        # 1 s on, 2 s off for 12 s never sustains 10 s of high envelope; the
        # slow release bridges zero crossings but not multi-second gaps.
        guard = DutyGuard(sample_cap=0.06, window_seconds=10, cooldown_seconds=5)
        sr = 1000
        for i in range(12 * sr):
            now = i / sr
            phase = now % 3.0
            value = 0.06 if phase < 1.0 else 0.0
            guard.apply(value, 0.0, now)
        self.assertEqual(guard.limited_reports, 0)
        self.assertFalse(guard.stats()['limited_now'])


if __name__ == '__main__':
    unittest.main()
