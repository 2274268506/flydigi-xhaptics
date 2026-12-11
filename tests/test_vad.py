# SPDX-License-Identifier: GPL-3.0-or-later
import math
from pathlib import Path
import random
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from vad import VoiceDetector, rms, speech_probability, zero_crossing_rate


def tone(hz, seconds=0.02, rate=48000, amp=0.2):
    n = int(rate * seconds)
    return [amp * math.sin(2 * math.pi * hz * i / rate) for i in range(n)]


class Features(unittest.TestCase):
    def test_rms_and_zcr(self):
        self.assertEqual(rms([]), 0.0)
        self.assertAlmostEqual(rms([0.5, -0.5, 0.5, -0.5]), 0.5)
        self.assertAlmostEqual(zero_crossing_rate([1, -1, 1, -1]), 1.0)
        self.assertEqual(zero_crossing_rate([1, 1, 1]), 0.0)

    def test_silence_is_zero(self):
        self.assertEqual(speech_probability([0.0] * 480), 0.0)

    def test_speech_band_ordering(self):
        p_low = speech_probability(tone(100))
        p_mid = speech_probability(tone(1000))
        p_high = speech_probability(tone(10000))
        self.assertLess(p_low, p_mid)
        self.assertLess(p_high, p_mid)
        for p in (p_low, p_mid, p_high):
            self.assertTrue(0.0 <= p <= 1.0)

    def test_noise_is_in_range(self):
        random.seed(3)
        noise = [random.uniform(-0.2, 0.2) for _ in range(480)]
        p = speech_probability(noise)
        self.assertTrue(0.0 <= p <= 1.0)


class Detector(unittest.TestCase):
    def test_streaming_hops(self):
        detector = VoiceDetector(hop=480)
        data = struct.pack('<1440f', *tone(1000, seconds=0.03, rate=48000))
        results = detector.feed(data)
        self.assertEqual(len(results), 3)  # 0.03 s = 3 hops
        self.assertTrue(all(0.0 <= p <= 1.0 for p in results))

    def test_validation(self):
        with self.assertRaises(ValueError):
            VoiceDetector(hop=0)
        with self.assertRaises(ValueError):
            VoiceDetector(alpha=0)
        for rate in (0, -1, True, 3000, 48000.0, 200000):
            with self.assertRaises(ValueError): VoiceDetector(sample_rate=rate)
        for alpha in (1, float('nan'), float('inf')):
            with self.assertRaises(ValueError): VoiceDetector(alpha=alpha)
        for hop in (True, 48001):
            with self.assertRaises(ValueError): VoiceDetector(hop=hop)

    def test_nonfinite_audio_cannot_poison_later_hops(self):
        detector = VoiceDetector()
        for invalid in (float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                detector.feed(struct.pack('<480f', *([invalid] * 480)))
        self.assertEqual(detector.feed(bytes(480 * 4)), [0.0])
        self.assertTrue(math.isfinite(detector.stats()['p_voice']))

    def test_input_fragmentation_does_not_change_scores(self):
        raw = struct.pack('<1440f', *tone(1000, seconds=0.03))
        expected = VoiceDetector().feed(raw)
        split = VoiceDetector(); actual = []
        for index in range(0, len(raw), 137):
            actual.extend(split.feed(raw[index:index + 137]))
        self.assertEqual(actual, expected)



if __name__ == '__main__':
    unittest.main()
