# SPDX-License-Identifier: GPL-3.0-or-later
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from pcm_source import SourcePolicy


class Priority(unittest.TestCase):
    def test_pcm_hold_boundary_and_return(self):
        policy = SourcePolicy()
        self.assertTrue(policy.pcm_received(0))
        self.assertFalse(policy.update(500_000_000, True, True))
        self.assertEqual(policy.current, 'pcm')
        self.assertTrue(policy.update(500_000_001, True, True))
        self.assertEqual(policy.current, 'rumble')
        self.assertTrue(policy.pcm_received(510_000_000))
        self.assertEqual(policy.current, 'pcm')
        self.assertEqual(policy.transitions, 3)

    def test_disabled_or_expired_rumble_enters_waiting(self):
        policy = SourcePolicy()
        policy.pcm_received(0)
        self.assertTrue(policy.update(600_000_000, True, False))
        self.assertEqual(policy.current, 'waiting')
        self.assertTrue(policy.update(610_000_000, True, True))
        self.assertEqual(policy.current, 'rumble')
        self.assertTrue(policy.update(620_000_000, False, True))
        self.assertEqual(policy.current, 'waiting')
        self.assertFalse(policy.update(630_000_000, False, True))

    def test_each_valid_pcm_refreshes_priority_window(self):
        policy = SourcePolicy()
        policy.pcm_received(0)
        self.assertFalse(policy.pcm_received(400_000_000))
        policy.update(600_000_000, True, True)
        self.assertEqual(policy.current, 'pcm')
        self.assertEqual(policy.transitions, 1)
