#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Soft peak shaping on the PCM grip path. Offline: synthetic frames only, no device."""
import math
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import numpy as np  # noqa: E402
import pcm_grip_map as pg  # noqa: E402
from haptic_quality import shape_sample  # noqa: E402
from safety_limits import SAMPLE_CAP  # noqa: E402
from start_moonlight import build_pcm_command  # noqa: E402


def loud_signal(n=9600):
    rnd = random.Random(11)
    return [(int(30000 * math.sin(i * .04) + rnd.gauss(0, 900)), int(22000 * math.sin(i * .027))) for i in range(n)]


def run(shaping, gain=1.0):
    stream = pg.PcmStream(gain, shaping)
    out = stream.push(loud_signal()) + stream.flush()
    return stream, out


class SoftShape(unittest.TestCase):
    def test_vector_form_matches_scalar_shape_sample(self):
        values = np.concatenate([np.linspace(-1.0, 1.0, 2001), np.array([0.0, SAMPLE_CAP, -SAMPLE_CAP,
                                                                          SAMPLE_CAP * 2 / 3, 1e-12])])
        got = pg.soft_shape(np, values, SAMPLE_CAP)
        for value, shaped in zip(values.tolist(), got.tolist()):
            self.assertAlmostEqual(shaped, shape_sample(value, SAMPLE_CAP, 'soft'), places=14)

    def test_identity_below_knee_and_never_above_cap(self):
        values = np.linspace(-0.5, 0.5, 4001)
        shaped = pg.soft_shape(np, values, SAMPLE_CAP)
        knee = SAMPLE_CAP * pg.KNEE
        inside = np.abs(values) <= knee
        self.assertTrue(np.array_equal(shaped[inside], values[inside]))
        self.assertLessEqual(float(np.max(np.abs(shaped))), SAMPLE_CAP)

    def test_monotonic_and_odd(self):
        values = np.linspace(0.0, 1.0, 5001)
        shaped = pg.soft_shape(np, values, SAMPLE_CAP)
        self.assertTrue(np.all(np.diff(shaped) >= 0))
        self.assertTrue(np.array_equal(pg.soft_shape(np, -values, SAMPLE_CAP), -shaped))


class Stream(unittest.TestCase):
    def test_default_is_hard_and_unchanged(self):
        stream, out = run('hard')
        reference, _ = pg.pcm_to_grip(loud_signal(), 1.0)
        self.assertEqual(out, reference)
        self.assertEqual(stream.shaped, 0)

    def test_soft_stays_within_cap_and_removes_flat_tops(self):
        hard_stream, hard = run('hard')
        soft_stream, soft = run('soft')
        peak = max(max(abs(l), abs(r)) for l, r in soft)
        self.assertLessEqual(peak, SAMPLE_CAP)
        flat = lambda out: sum(1 for l, r in out if max(abs(l), abs(r)) >= 0.999 * SAMPLE_CAP)
        self.assertGreater(flat(hard), 100)                 # the fixture really saturates
        self.assertLess(flat(soft), flat(hard) / 10)
        self.assertGreater(soft_stream.shaped, 0)
        self.assertEqual(soft_stream.clipped, hard_stream.clipped)   # same count of over-cap samples

    def test_soft_equals_hard_when_signal_is_below_knee(self):
        quiet = [(int(1500 * math.sin(i * .05)), 0) for i in range(4800)]
        results = []
        for shaping in ('hard', 'soft'):
            stream = pg.PcmStream(0.3, shaping)
            results.append(stream.push(quiet) + stream.flush())
        self.assertEqual(results[0], results[1])

    def test_chunking_does_not_change_soft_output(self):
        frames = loud_signal(4800)
        whole = pg.PcmStream(1.0, 'soft')
        expected = whole.push(frames) + whole.flush()
        chunked = pg.PcmStream(1.0, 'soft')
        out = []
        for i in range(0, len(frames), 97):
            out += chunked.push(frames[i:i + 97])
        out += chunked.flush()
        self.assertEqual(out, expected)

    def test_unknown_mode_is_refused(self):
        with self.assertRaises(ValueError):
            pg.PcmStream(0.3, 'boost')
        with self.assertRaises(ValueError):
            pg.PcmFeed(0.3, 'boost')

    def test_feed_passes_shaping_to_stream(self):
        self.assertEqual(pg.PcmFeed(0.3, 'soft').stream.shaping, 'soft')
        self.assertEqual(pg.PcmFeed(0.3).stream.shaping, 'hard')

    def test_stats_count_both_channels_and_report_clip_ratio(self):
        frames = loud_signal(4800)
        stream = pg.PcmStream(1.0, 'soft')
        stream.push(frames)
        stream.flush()
        stats = stream.stats()
        self.assertEqual(stats['mapped_pairs'], stream.mapped_pairs)
        self.assertEqual(stats['mapped_channel_samples'], stream.mapped_pairs * 2)
        self.assertEqual(stats['clipped_channel_samples'], stream.clipped)
        self.assertGreater(stats['clip_ratio'], 0)
        self.assertGreater(stats['shaped_channel_samples'], 0)

    def test_stats_without_samples_has_unknown_ratio(self):
        stats = pg.PcmStream(0.3).stats()
        self.assertEqual(stats['mapped_pairs'], 0)
        self.assertIsNone(stats['clip_ratio'])


class Launcher(unittest.TestCase):
    def _profile(self, **extra):
        root = os.path.join(os.path.dirname(__file__), '..')
        here = os.path.join(root, 'tests', 'test_pcm_soft_shaping.py')
        base = {'schema': 1, 'kind': 'experimental-audio-only-grip-profile', 'name': 't',
                'sample_cap': SAMPLE_CAP, 'native_rumble_mix': False, 'native_rumble_mode': 'off',
                'default_seconds': 30, 'preset': here, 'auto_gain': here, 'baseline': here}
        base.update(extra)
        return base

    def test_soft_is_passed_to_live_grip_for_pcm(self):
        cmd = build_pcm_command(self._profile(peak_shaping='soft'), pcm_socket='/tmp/x/p.sock')
        self.assertEqual(cmd[cmd.index('--peak-shaping') + 1], 'soft')

    def test_hard_and_absent_add_no_flag(self):
        for extra in ({}, {'peak_shaping': 'hard'}):
            cmd = build_pcm_command(self._profile(**extra), pcm_socket='/tmp/x/p.sock')
            self.assertNotIn('--peak-shaping', cmd)

    def test_invalid_mode_is_refused(self):
        with self.assertRaises(ValueError):
            build_pcm_command(self._profile(peak_shaping='boost'), pcm_socket='/tmp/x/p.sock')


if __name__ == '__main__':
    unittest.main()
