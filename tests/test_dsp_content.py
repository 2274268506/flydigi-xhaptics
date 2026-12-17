import sys
import math
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from dsp_content import ContentFilter, read_mode

class Content(unittest.TestCase):
    def test_game_unchanged(self):
        pairs = [(.1, -.2)] * 8
        self.assertIs(ContentFilter('game').process(pairs), pairs)

    def test_continuous_energy_and_channel_isolation(self):
        signal = [(math.sin(i * .5) * .25, 0) for i in range(4000)]
        for mode in ('music', 'movie'):
            output = ContentFilter(mode).process(signal)
            self.assertTrue(all(right == 0 for left, right in output))
            self.assertLess(max(abs(left) for left, _ in output), .3)
            self.assertLess(sum(left*left for left, _ in output[-1000:]),
                            sum(left*left for left, _ in signal[-1000:]))
            stream = ContentFilter(mode)
            chunked = []
            for i in range(0, len(signal), 8): chunked.extend(stream.process(signal[i:i+8]))
            self.assertEqual(output, chunked)

    def test_compression_has_fast_attack_and_slower_release(self):
        for mode in ('music', 'movie'):
            filt = ContentFilter(mode)
            self.assertGreater(filt.attack, filt.release)
            filt.process([(.25, 0)] * 2000)
            compressed = filt.gain[0]
            self.assertLess(compressed, .3)
            self.assertEqual(filt.gain[1], 1)
            filt.process([(0, 0)] * 4000)
            self.assertGreater(filt.gain[0], .99)
            self.assertLessEqual(filt.gain[0], 1)
            self.assertEqual(filt.process([(0, 0)] * 8), [(0., 0.)] * 8)

    def test_weak_signal_is_not_boosted(self):
        filt = ContentFilter('music')
        output = filt.process([(.01, -.01)] * 1000)
        self.assertEqual(filt.gain, [1., 1.])
        self.assertTrue(all(abs(value) <= .01 for pair in output for value in pair))

    def test_defaults_and_invalid(self):
        self.assertEqual(read_mode({}), 'game')
        with self.assertRaises(ValueError): read_mode({'dsp_content_mode':'invalid'})
