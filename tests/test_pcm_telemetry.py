import sys
import tempfile
import unittest
import json
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from pcm_telemetry import SegmentStats
import pcm_telemetry as telemetry
from types import SimpleNamespace


class Telemetry(unittest.TestCase):
    def test_disk_failures_are_counted_without_interrupting_writer_shutdown(self):
        snapshot = {'sample_monotonic_ns': 123, 'reports_sent': 7}
        class Done:
            def is_set(self): return False
            def wait(self, seconds): return True
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'pcm-live.json'
            path.with_name('observer-enabled').touch()
            result = {'pcm_continuous': True}
            with patch.object(telemetry, 'atomic_json', side_effect=OSError('disk full')):
                telemetry.pcm_status_writer(path, SimpleNamespace(telemetry_snapshot=snapshot), 'test', 1, Done(), result)
            self.assertEqual(result['telemetry_live_write_errors'], 1)
            self.assertEqual(result['telemetry_write_errors'], 2)

    def test_background_save_preserves_published_sample_time(self):
        snapshot = {'sample_monotonic_ns': 123, 'reports_sent': 7}
        class Done:
            def is_set(self): return False
            def wait(self, seconds): return True
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'pcm-live.json'
            path.with_name('observer-enabled').touch()
            result = {}
            telemetry.pcm_status_writer(path, SimpleNamespace(telemetry_snapshot=snapshot), 'test', 1, Done(), result)
            self.assertEqual(json.loads(path.read_text())['sample_monotonic_ns'], 123)
            self.assertEqual(result['telemetry_write_errors'], 0)

    def test_final_partial_segment_and_recovery_preserve_counts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'pcm-live.json'
            stats = SegmentStats(path, 'session', 1, 0)
            snapshot = {'sample_monotonic_ns': 1, 'reports_sent': 3750}
            try:
                self.assertTrue(stats.save(snapshot, 30))
                snapshot['reports_sent'] = 4000
                with patch('pcm_telemetry.atomic_json', side_effect=OSError('disk unavailable')):
                    self.assertFalse(stats.save(snapshot, 32))
                snapshot['reports_sent'] = 4100
                self.assertTrue(stats.save(snapshot, 33, final=True))
                record = json.loads(path.with_name('pcm-segment-latest.json').read_text())
                self.assertEqual(record['delta']['reports_sent'], 350)
                self.assertEqual(record['elapsed_seconds'], 3)
                self.assertTrue(record['final'])
                self.assertEqual(stats.errors, 1)
                self.assertEqual(len(path.with_name('pcm-segments.jsonl').read_text().splitlines()), 2)
            finally:
                stats.close()
            restarted = SegmentStats(path, 'session', 2, 34)
            try:
                self.assertTrue(restarted.save(snapshot, 35, final=True))
                self.assertEqual(len(path.with_name('pcm-segments.jsonl').read_text().splitlines()), 3)
            finally:
                restarted.close()
