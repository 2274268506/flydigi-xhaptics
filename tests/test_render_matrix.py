# SPDX-License-Identifier: GPL-3.0-or-later
import math
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from render_preset_matrix import stats


class Stats(unittest.TestCase):
    def test_stats_aggregates_f32_samples(self):
        values = [0.1, -0.2, 0.3, -0.4, 0.5, -0.6, 0.7, -0.8]
        data = struct.pack('<8f', *values)
        result = stats(data)
        self.assertEqual(result['nonzero'], 8)
        self.assertAlmostEqual(result['mean_abs'], sum(abs(v) for v in values) / 8, places=5)
        self.assertAlmostEqual(result['rms'], math.sqrt(sum(v * v for v in values) / 8), places=5)

    def test_stats_handles_silence(self):
        result = stats(struct.pack('<8f', *([0.0] * 8)))
        self.assertEqual(result['nonzero'], 0)
        self.assertEqual(result['mean_abs'], 0.0)
        self.assertEqual(result['rms'], 0.0)


if __name__ == '__main__':
    unittest.main()
