# SPDX-License-Identifier: GPL-3.0-or-later
import json
import os
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from feedback_protocol import validate_grip_event, rejection_reason


class GripProtocol(unittest.TestCase):
    def setUp(self):
        self.now = 1_000_000_000
        self.event = dict(schema=1, event='moonlight_feedback', kind='grip', player=0,
                          low=100, high=200, duration_ms=30000, sequence=1,
                          pid=os.getpid(), monotonic_ns=self.now, physical_forwarded=False)

    def parse(self, changes=None, sequences=None, now=None):
        return validate_grip_event(json.dumps({**self.event, **(changes or {})}).encode(), os.getuid(),
                                   os.getpid(), 0, self.now if now is None else now,
                                   {} if sequences is None else sequences)

    def test_duration_is_bounded_and_sequence_is_committed(self):
        sequences = {}
        parsed = self.parse(sequences=sequences)
        self.assertEqual(parsed['expiry_monotonic_ns'], self.now + 250_000_000)
        with self.assertRaises(ValueError) as caught:
            self.parse(sequences=sequences)
        self.assertEqual(rejection_reason(caught.exception), 'rumble_replay')

    def test_freshness_boundary_is_shared(self):
        self.assertIsNotNone(self.parse(now=self.now + 250_000_000))
        with self.assertRaises(ValueError) as caught:
            self.parse(now=self.now + 250_000_001)
        self.assertEqual(rejection_reason(caught.exception), 'rumble_stale_or_future')

    def test_other_feedback_kind_is_not_rumble(self):
        self.assertIsNone(self.parse({'kind': 'trigger'}))

    def test_player_mismatch_and_zero_duration(self):
        with self.assertRaises(ValueError) as caught:
            self.parse({'player': 1})
        self.assertEqual(rejection_reason(caught.exception), 'rumble_sender_or_player')
        self.assertEqual(self.parse({'duration_ms': 0})['expiry_monotonic_ns'], self.now)
