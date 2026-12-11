#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import array
import math
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import envelope_sweep as es  # noqa: E402
from safety_limits import SAMPLE_CAP  # noqa: E402


class Sweep(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        samples = array.array('h')
        for i in range(48000):
            level = int(6000 * math.sin(i * 0.05)) if (i // 4800) % 2 == 0 else 0
            samples.extend([level, level])
        self.path = os.path.join(self.tmp.name, 'rec.s16le')
        with open(self.path, 'wb') as f:
            f.write(samples.tobytes())

    def tearDown(self):
        self.tmp.cleanup()

    def test_rows_cover_baseline_and_each_head_value_within_cap(self):
        rows = es.sweep(self.path, 0.3, [3.0, 6.0], seconds=1.0)
        self.assertEqual([r['head_db'] for r in rows], [0.0, 3.0, 6.0])
        self.assertEqual(rows[0]['heads'], 0)
        for row in rows:
            self.assertLessEqual(row['peak'], SAMPLE_CAP + 1e-9)

    def test_silence_produces_no_heads(self):
        silent = os.path.join(self.tmp.name, 'silent.s16le')
        with open(silent, 'wb') as f:
            f.write(bytes(48000 * 4))
        rows = es.sweep(silent, 0.3, [6.0], seconds=1.0)
        self.assertEqual(rows[1]['heads'], 0)
        self.assertEqual(rows[1]['peak'], 0.0)


if __name__ == '__main__':
    unittest.main()
