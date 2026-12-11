#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
from event_log_budget import EventLogBudget  # noqa: E402


def pcm(i):
    return {'kind': 'pcm_observed', 'sequence': i, 'pad': 'x' * 200}


class Budget(unittest.TestCase):
    def test_event_count_limit_records_omissions(self):
        budget = EventLogBudget(max_events=2)
        self.assertIsNotNone(budget.admit({'kind': 'grip'}))
        self.assertIsNotNone(budget.admit({'kind': 'grip'}))
        self.assertIsNone(budget.admit({'kind': 'grip'}))
        self.assertEqual(budget.events_written, 2)
        self.assertEqual(budget.omitted_by_kind['grip'], 1)

    def test_pcm_stops_at_its_share_but_other_kinds_still_fit(self):
        b = EventLogBudget(maximum=10_000, pcm_share=0.8)
        for i in range(1000):
            b.admit(pcm(i))
        self.assertLessEqual(b.written, 8000)
        self.assertGreater(b.omitted, 0)
        self.assertIsNotNone(b.admit({'kind': 'grip', 'pad': 'y'}))   # rare late event is kept

    def test_omissions_are_counted_per_kind(self):
        b = EventLogBudget(maximum=300, pcm_share=0.5)
        for i in range(10):
            b.admit(pcm(i))
        self.assertEqual(b.omitted_by_kind.get('pcm_observed'), b.omitted)
        self.assertGreater(b.omitted, 0)

    def test_rejects_bad_parameters(self):
        for kwargs in ({'maximum': 0}, {'maximum': True}, {'pcm_share': 0}, {'pcm_share': 1.5}):
            with self.assertRaises(ValueError):
                EventLogBudget(**kwargs)


if __name__ == '__main__':
    unittest.main()
