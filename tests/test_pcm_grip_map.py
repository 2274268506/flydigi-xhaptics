#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import pcm_grip_map as pg  # noqa: E402
from safety_limits import SAMPLE_CAP  # noqa: E402
from convert_haptic_pcm import resample, CAP  # noqa: E402


def tone(n, amp=10000):
    return [(int(amp * math.sin(i * 0.05)), int(amp * math.sin(i * 0.031))) for i in range(n)]


class PcmGrip(unittest.TestCase):
    def test_matches_offline_resample_for_same_gain(self):
        s = tone(4800)
        pairs, clipped = pg.pcm_to_grip(s, 0.5)
        from convert_haptic_pcm import filter_pairs, _scale_to_output
        from safety_limits import SAMPLE_CAP
        ref_pairs, ref_clipped = _scale_to_output(filter_pairs(s), 0.5, cap=SAMPLE_CAP)
        self.assertEqual(pairs, ref_pairs)
        self.assertEqual(clipped, ref_clipped)

    def test_output_never_exceeds_cap(self):
        pairs, clipped = pg.pcm_to_grip(tone(4800, 32767), 1.0)
        from safety_limits import SAMPLE_CAP
        self.assertLessEqual(max(max(abs(l), abs(r)) for l, r in pairs), SAMPLE_CAP + 1e-12)
        self.assertGreater(clipped, 0)

    def test_gain_is_pcm_only_and_bounded(self):
        for bad in (0, -0.1, 1.5, float('nan'), True):
            with self.assertRaises(ValueError):
                pg.pcm_to_grip(tone(48), bad)

    def test_lower_pcm_gain_gives_lower_output(self):
        s = tone(4800, 8000)
        hi = max(max(abs(l), abs(r)) for l, r in pg.pcm_to_grip(s, 1.0)[0])
        lo = max(max(abs(l), abs(r)) for l, r in pg.pcm_to_grip(s, 0.2)[0])
        self.assertLess(lo, hi)



class PcmStreamTests(unittest.TestCase):
    def _signal(self, n):
        import random
        rnd = random.Random(11)
        return [(int(15000 * math.sin(i * .05) + rnd.gauss(0, 800)),
                 int(9000 * math.sin(i * .031))) for i in range(n)]

    def test_chunked_stream_equals_full_stream_exactly(self):
        import random
        s = self._signal(9600)
        full, _ = pg.pcm_to_grip(s, 0.3)
        rnd = random.Random(5)
        stream = pg.PcmStream(0.3)
        out = []
        pos = 0
        while pos < len(s):
            step = rnd.choice([240, 1, 47, 48, 49, 240, 500])
            out.extend(stream.push(s[pos:pos + step]))
            pos += step
        out.extend(stream.flush())
        self.assertEqual(out, full)

    def test_packet_boundaries_add_no_discontinuity(self):
        s = self._signal(4800)
        full, _ = pg.pcm_to_grip(s, 0.1)
        stream = pg.PcmStream(0.1)
        out = []
        for i in range(0, len(s), 240):
            out.extend(stream.push(s[i:i + 240]))
        out.extend(stream.flush())
        self.assertEqual(max(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in zip(out, full)), 0.0)

    def test_stream_bounds_and_gain_validation(self):
        with self.assertRaises(ValueError):
            pg.PcmStream(0)
        stream = pg.PcmStream(1.0)
        out = stream.push(self._signal(2400)) + stream.flush()
        from safety_limits import SAMPLE_CAP
        self.assertLessEqual(max(max(abs(l), abs(r)) for l, r in out), SAMPLE_CAP + 1e-12)

    def test_memory_is_bounded(self):
        stream = pg.PcmStream(0.1)
        for _ in range(200):
            stream.push(self._signal(240))
        self.assertLess(len(stream.bl), 240 + 800)



class PcmFeedTests(unittest.TestCase):
    def test_reset_keeps_lifetime_mapping_and_counts_discarded_pairs(self):
        feed = pg.PcmFeed(.8, shaping='soft')
        feed.push_frames(tone(960, amp=30000))
        first = feed.stream.stats()
        queued = len(feed.ready)
        self.assertGreater(first['mapped_pairs'], 0)
        feed.reset_mapping()
        self.assertEqual(feed.ready, [])
        self.assertEqual(feed.discarded_pairs, queued)
        self.assertEqual(feed.mapping_stats()['mapped_pairs'], first['mapped_pairs'])
        feed.push_frames(tone(960, amp=30000))
        current = feed.stream.stats()
        total = feed.mapping_stats()
        for key in ('mapped_pairs', 'mapped_channel_samples', 'clipped_channel_samples', 'shaped_channel_samples'):
            self.assertEqual(total[key], first[key] + current[key])
        self.assertEqual(total['mapping_resets'], 1)
        self.assertEqual(total['clip_ratio'], round(total['clipped_channel_samples'] / total['mapped_channel_samples'], 6))

    def test_backlog_trim_and_reset_both_preserve_discard_count(self):
        feed = pg.PcmFeed(.2)
        feed.max_ready = 8
        feed.push_frames(tone(4800))
        self.assertEqual(len(feed.ready), 8)
        dropped = feed.discarded_pairs
        self.assertGreater(dropped, 0)
        feed.reset_mapping()
        self.assertEqual(feed.discarded_pairs, dropped + 8)

    def test_empty_feed_outputs_neutral_then_accepts_resumed_pcm(self):
        feed = pg.PcmFeed(0.1)
        self.assertEqual(feed.take(8), [(0.0, 0.0)] * 8)
        self.assertEqual(feed.underruns, 1)
        feed.push_frames([(16000, -16000)] * 1200)
        self.assertTrue(any(left != 0 or right != 0 for left, right in feed.take(8)))
        self.assertEqual(feed.underruns, 1)

    def test_take_zero_fills_underrun_and_counts_it(self):
        feed = pg.PcmFeed(0.1)
        out = feed.take(8)
        self.assertEqual(out, [(0.0, 0.0)] * 8)
        self.assertEqual(feed.underruns, 1)

    def test_pushed_audio_comes_out_in_order_with_pcm_gain_only(self):
        s = [(int(12000 * math.sin(i * .05)), int(9000 * math.sin(i * .03))) for i in range(4800)]
        feed = pg.PcmFeed(0.2)
        feed.push_frames(s)
        feed.close()
        full, _ = pg.pcm_to_grip(s, 0.2)
        got = []
        while len(got) < len(full):
            got.extend(feed.take(8))
        self.assertEqual(got[:len(full)], full)

    def test_rejects_bad_count(self):
        feed = pg.PcmFeed(0.1)
        for bad in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                feed.take(bad)



class EnvelopeNormalizerTests(unittest.TestCase):
    def test_default_is_no_op(self):
        n = pg.EnvelopeNormalizer()
        pairs = [(0.01, -0.01)] * 8
        self.assertEqual(n.process(pairs), pairs)

    def test_quiet_passage_is_boosted_toward_target_within_bounds(self):
        n = pg.EnvelopeNormalizer(target=0.06, floor=0.002, max_boost=8.0, attack=1.0, release=1.0)
        out = n.process([(0.01, 0.0)] * 8)
        self.assertAlmostEqual(out[0][0], 0.06, places=9)   # 0.01 * 6 reaches target
        self.assertLessEqual(max(abs(v) for pair in out for v in pair), 0.06 + 1e-12)

    def test_silence_and_noise_floor_are_not_boosted(self):
        n = pg.EnvelopeNormalizer(max_boost=8.0, attack=1.0, release=1.0)
        self.assertEqual(n.process([(0.0005, 0.0)] * 8), [(0.0005, 0.0)] * 8)
        self.assertEqual(n.boosted_ticks, 0)

    def test_transients_are_not_driven_past_target_or_attenuated(self):
        n = pg.EnvelopeNormalizer(target=0.06, max_boost=8.0, attack=0.5)
        transient = [(0.04, -0.02)] * 8
        out = n.process(transient)
        self.assertAlmostEqual(out[0][0], 0.06)
        self.assertAlmostEqual(out[0][1], -0.03)
        loud = [(0.20, -0.10)] * 8
        self.assertEqual(n.process(loud), loud)

    def test_high_target_boost_does_not_flatten_transient_at_cap(self):
        n = pg.EnvelopeNormalizer(target=0.20, max_boost=8.0, attack=0.5)
        out = n.process([(0.16, -0.08)] * 8)
        self.assertAlmostEqual(out[0][0], 0.20)
        self.assertAlmostEqual(out[0][1], -0.10)
        self.assertLess(max(abs(v) for pair in out for v in pair), SAMPLE_CAP)

    def test_below_floor_is_not_boosted_after_loud_audio(self):
        n = pg.EnvelopeNormalizer(floor=0.002, max_boost=8.0)
        n.process([(0.04, 0.0)] * 8)
        quiet = [(0.001, -0.001)] * 8
        self.assertEqual(n.process(quiet), quiet)

    def test_rejects_bad_parameters(self):
        for kwargs in ({'target': SAMPLE_CAP * 1.1}, {'floor': 0.1}, {'max_boost': 0.5}, {'max_boost': 17},
                       {'attack': 0}, {'release': float('nan')}):
            with self.assertRaises(ValueError):
                pg.EnvelopeNormalizer(**kwargs)


if __name__ == '__main__':
    unittest.main()
