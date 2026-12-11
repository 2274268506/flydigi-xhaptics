# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path
import sys
import json
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from session_progress import session_progress


class Progress(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.summary = {'session_id': 'current', 'latest_cycle': 2, 'cycles_started': 2, 'cycles_recorded': 1}
        self.record = {'session_id': 'current', 'cycle': 2, 'segment': 3, 'final': False}

    def write(self, changes=None):
        (self.root / 'pcm-segment-latest.json').write_text(json.dumps({**self.record, **(changes or {})}))

    def test_process_attempts_and_segments_are_distinct(self):
        self.write()
        result = session_progress(self.summary, self.root, True)
        self.assertEqual(result['consumer_starts'], 2)
        self.assertEqual(result['completed_runs'], 1)
        self.assertEqual(result['statistics_segments'], 3)
        self.assertFalse(result['latest_segment_final'])

    def test_old_or_malformed_segments_are_never_attributed(self):
        for changes in ({'session_id': 'old'}, {'cycle': 1}, {'cycle': True}, {'segment': True}, {'segment': -1}):
            with self.subTest(changes=changes):
                self.write(changes)
                self.assertIsNone(session_progress(self.summary, self.root, True)['statistics_segments'])
        for contents in ('[]', '{', 'x'*8193):
            (self.root / 'pcm-segment-latest.json').write_text(contents)
            self.assertIsNone(session_progress(self.summary, self.root, True)['statistics_segments'])

    def test_missing_and_bounded_runs_keep_segment_count_unknown(self):
        self.assertIsNone(session_progress(self.summary, self.root, True)['statistics_segments'])
        self.write()
        self.assertIsNone(session_progress(self.summary, self.root, False)['statistics_segments'])

    def test_final_tail_is_included_in_saved_segments(self):
        self.write({'final': True, 'segment': 4})
        result = session_progress(self.summary, self.root, True)
        self.assertEqual(result['statistics_segments'], 4)
        self.assertTrue(result['latest_segment_final'])
