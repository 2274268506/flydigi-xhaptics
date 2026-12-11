#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
from grip_envelope import GripEnvelopeShaper  # noqa: E402
from safety_limits import SAMPLE_CAP  # noqa: E402


def tick(level):
    return [(level, level)] * 8


class EnvelopeShaper(unittest.TestCase):
    def test_default_is_a_no_op(self):
        s = GripEnvelopeShaper()
        for level in (0.0, 0.02, 0.05, 0.0):
            self.assertEqual(s.process(tick(level)), tick(level))
        self.assertEqual(s.heads, 0)

    def test_head_boosts_rising_edge_then_decays_to_unity(self):
        s = GripEnvelopeShaper(head_db=6.0, head_ms=30.0, lockout_ms=0.0, threshold=0.004, release_ms=1000.0)
        first = s.process(tick(0.02))[0][0]
        self.assertGreater(first, 0.02)          # boosted at the edge
        for _ in range(10):                      # well past head_ms
            last = s.process(tick(0.02))[0][0]
        self.assertAlmostEqual(last, 0.02, places=9)

    def test_lockout_blocks_a_second_head(self):
        s = GripEnvelopeShaper(head_db=6.0, head_ms=10.0, lockout_ms=200.0, threshold=0.004, release_ms=1000.0)
        s.process(tick(0.02))
        for _ in range(3):
            s.process(tick(0.0))                 # falls below threshold inside the lockout window
        self.assertEqual(s.heads, 1)
        s.process(tick(0.02))                    # re-rising edge, still locked out
        self.assertEqual(s.heads, 1)

    def test_release_is_silent_after_release_ms(self):
        s = GripEnvelopeShaper(head_db=0.0, release_ms=24.0, threshold=0.004)
        s.process(tick(0.02))
        s.process(tick(0.0))
        s.process(tick(0.0))
        s.process(tick(0.0))
        self.assertEqual(s.process(tick(0.0)), tick(0.0))

    def test_output_never_exceeds_cap(self):
        s = GripEnvelopeShaper(head_db=12.0, head_ms=30.0, lockout_ms=0.0, threshold=0.004, release_ms=1000.0)
        for level in (0.05, 0.06, 0.05):
            out = s.process(tick(level))
            self.assertLessEqual(max(abs(v) for pair in out for v in pair), SAMPLE_CAP + 1e-12)

    def test_rejects_bad_parameters(self):
        for kwargs in ({'head_db': 13.0}, {'head_db': -1.0}, {'head_ms': 201.0},
                       {'lockout_ms': float('nan')}, {'threshold': SAMPLE_CAP * 1.1}, {'release_ms': -1}):
            with self.assertRaises(ValueError):
                GripEnvelopeShaper(**kwargs)


if __name__ == '__main__':
    unittest.main()
