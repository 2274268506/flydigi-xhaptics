# SPDX-License-Identifier: GPL-3.0-or-later
import json
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from safety_limits import SAMPLE_CAP
from native_rumble import NativeRumbleFeed, RumbleState


def line(left, right, event='virtual_rumble'):
    return (json.dumps({'event': event, 'left': left, 'right': right}) + '\n').encode()


def silence():
    return [(0.0, 0.0)] * 8


class RumbleFeedTests(unittest.TestCase):
    def test_split_json_lines_and_ignored_control_events(self):
        mixer = NativeRumbleFeed()
        raw = line(64, 32) + line(64, 32)
        mixer.feed(b'{"event":"virtual_created"}\n' + raw[:7], 1.0)
        self.assertEqual(mixer.rumble.updates, 0)  # partial line buffered
        self.assertEqual(mixer.ignored_lines, 1)
        mixer.feed(raw[7:], 1.0)
        self.assertEqual(mixer.rumble.updates, 2)
        self.assertEqual(mixer.rumble.left, 64)
        self.assertEqual(mixer.rumble.right, 32)
        self.assertEqual(mixer.rumble.active_updates, 2)

    def test_malformed_and_out_of_range_lines_are_counted_not_fatal(self):
        mixer = NativeRumbleFeed()
        mixer.feed(b'not json\n', 1.0)
        mixer.feed(b'[]\n', 1.0)
        mixer.feed(line(300, 0), 1.0)
        mixer.feed(line(True, 0), 1.0)
        mixer.feed(line(0, 0), 1.0)
        self.assertEqual(mixer.invalid_lines, 4)
        self.assertEqual(mixer.rumble.updates, 1)
        self.assertEqual(mixer.rumble.sample(1.0), (0, 0, False))

    def test_audio_takes_precedence_over_rumble(self):
        mixer = NativeRumbleFeed()
        mixer.feed(line(255, 255), 1.0)
        pcm = [(0.04, -0.04)] * 8
        mixed = mixer.mix(pcm, 1.0)
        self.assertEqual(mixed, [(0.04, -0.04)] * 8)
        self.assertEqual(mixer.mixed_reports, 0)
        self.assertEqual(mixer.pcm_reports, 1)

    def test_dsp_and_native_overlay_share_pcm_cap(self):
        mixer=NativeRumbleFeed(mode='overlay',native_gain=1)
        mixer.feed(line(255,255),1.0)
        output=mixer.mix([(SAMPLE_CAP,-SAMPLE_CAP)]*8,1.0)
        self.assertEqual(mixer.sample_cap,SAMPLE_CAP)
        self.assertTrue(all(abs(v)<=SAMPLE_CAP for pair in output for v in pair))
        self.assertTrue(all(math.isfinite(v) for pair in output for v in pair))

    def test_silent_audio_falls_back_to_bounded_carrier(self):
        mixer = NativeRumbleFeed()
        mixer.feed(line(255, 255), 1.0)
        mixed = mixer.mix(silence(), 1.0)
        self.assertEqual(len(mixed), 8)
        self.assertEqual(mixer.mixed_reports, 1)
        left_peak = max(abs(left) for left, _ in mixed)
        right_peak = max(abs(right) for _, right in mixed)
        self.assertGreater(left_peak, 0)
        self.assertGreater(right_peak, 0)
        self.assertLessEqual(left_peak, SAMPLE_CAP)
        self.assertLessEqual(right_peak, SAMPLE_CAP)
        # 65 Hz left and 150 Hz right at 1 kHz are not identical sequences.
        self.assertNotEqual([left for left, _ in mixed], [right for _, right in mixed])

    def test_side_independent_precedence(self):
        mixer = NativeRumbleFeed()
        mixer.feed(line(0, 255), 1.0)
        pcm = [(0.04, 0.0)] * 8
        mixed = mixer.mix(pcm, 1.0)
        self.assertEqual([left for left, _ in mixed], [0.04] * 8)
        # Right side has no audio and rumble magnitude 255, so it must fall back.
        self.assertGreater(max(abs(right) for _, right in mixed), 0)
        self.assertEqual(mixer.mixed_reports, 1)

    def test_rumble_never_amplifies_audio_beyond_cap(self):
        mixer = NativeRumbleFeed(sample_cap=0.06)
        mixer.feed(line(255, 255), 1.0)
        mixed = mixer.mix([(5.0, -5.0)] * 8, 1.0)
        self.assertTrue(all(abs(left) <= 0.06 and abs(right) <= 0.06 for left, right in mixed))

    def test_stale_rumble_becomes_silent_and_is_counted_once(self):
        mixer = NativeRumbleFeed(stale_seconds=0.25)
        mixer.feed(line(200, 200), 1.0)
        mixer.mix(silence(), 1.2)
        self.assertEqual(mixer.mixed_reports, 1)
        mixer.mix(silence(), 1.3)  # > 0.25s stale
        self.assertEqual(mixer.rumble.sample(1.3), (0, 0, False))
        self.assertEqual(mixer.rumble.stale_drops, 1)
        mixer.mix(silence(), 1.4)
        self.assertEqual(mixer.rumble.stale_drops, 1)

    def test_no_feed_leaves_pcm_unchanged(self):
        mixer = NativeRumbleFeed()
        pcm = [(0.01, -0.02)] * 8
        self.assertEqual(mixer.mix(pcm, 1.0), pcm)
        self.assertEqual(mixer.mixed_reports, 0)

    def test_invalid_cap_and_bool_rejected(self):
        with self.assertRaises(ValueError): NativeRumbleFeed(sample_cap=SAMPLE_CAP + .001)
        with self.assertRaises(ValueError): RumbleState().update(1.0, 0, 1.0)
        with self.assertRaises(ValueError): RumbleState(stale_seconds=0)

    def test_stats_shape(self):
        mixer = NativeRumbleFeed()
        mixer.feed(line(1, 0), 1.0)
        stats = mixer.stats()
        for key in ('reports', 'pcm_reports', 'native_fallback_reports', 'invalid_lines',
                    'ignored_lines', 'eof', 'carrier_hz', 'sample_cap', 'rumble', 'policy'):
            self.assertIn(key, stats)
        self.assertEqual(stats['carrier_hz'], [65.0, 150.0])


if __name__ == '__main__':
    unittest.main()
