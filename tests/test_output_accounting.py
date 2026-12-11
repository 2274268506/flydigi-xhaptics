# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from output_accounting import record_completed_frame
from trigger_route import encode, MUTE, LEFT


class Accounting(unittest.TestCase):
    def test_sub_quantization_float_is_not_a_nonzero_wire_frame(self):
        result = {}
        frame = encode([(0.000001, 0)] * 8, MUTE, [0] * 8)
        self.assertFalse(record_completed_frame(result, frame, .000001, 0))
        self.assertEqual(result['reports_sent'], 1)
        self.assertEqual(result['float_nonzero_blocks'], 1)
        self.assertEqual(result.get('nonzero_reports', 0), 0)

    def test_trigger_only_count_and_first_nonzero_time_are_preserved(self):
        result = {}
        frame = encode([(0, 0)] * 8, LEFT, [.1] * 8)
        self.assertTrue(record_completed_frame(result, frame, 0, .1, True))
        first = result['first_nonzero_monotonic_ns']
        self.assertFalse(record_completed_frame(result, frame, 0, .1, True))
        self.assertEqual(result['first_nonzero_monotonic_ns'], first)
        self.assertEqual(result['nonzero_reports'], 2)
        self.assertEqual(result['trigger_reports'], 2)
        self.assertEqual(result['trigger_nonzero_blocks'], 2)
        self.assertEqual(result.get('float_nonzero_blocks', 0), 0)
