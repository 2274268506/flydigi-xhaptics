# SPDX-License-Identifier: GPL-3.0-or-later
import struct
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from check_auto_gain import output_stats, parse_gain


class ParseGain(unittest.TestCase):
    def test_positive_negative_and_missing(self):
        self.assertEqual(parse_gain('auto-gain min=+13.00 max=+15.50 final=+14.00 dB'),
                         {'min_db': 13.0, 'max_db': 15.5, 'final_db': 14.0})
        self.assertEqual(parse_gain('auto-gain min=-3.25 max=-3.25 final=-3.25 dB'),
                         {'min_db': -3.25, 'max_db': -3.25, 'final_db': -3.25})
        self.assertEqual(parse_gain('nothing'), {})
        self.assertEqual(parse_gain(None), {})


class OutputStats(unittest.TestCase):
    def test_aggregates(self):
        values = [0.1, -0.2, 0.3, -0.4]
        data = struct.pack('<4f', *values)
        stats = output_stats(data)
        self.assertEqual(stats['frames'], 2)
        self.assertEqual(stats['nonzero'], 4)
        self.assertAlmostEqual(stats['peak'], 0.4)
        self.assertAlmostEqual(stats['mean_abs'], sum(abs(v) for v in values) / 4)

    def test_empty(self):
        stats = output_stats(b'')
        self.assertEqual(stats['frames'], 0)
        self.assertEqual(stats['peak'], 0.0)
        self.assertEqual(stats['nonzero'], 0)


if __name__ == '__main__':
    unittest.main()
