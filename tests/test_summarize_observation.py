# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline verdicts over synthetic saved-observation directories; no devices."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from summarize_observation import summarize, render_text, diagnose, scan, render_scan


def write(directory, summary, events=()):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'summary.json').write_text(json.dumps(summary))
    with (directory / 'events.jsonl').open('w') as log:
        for event in events:
            log.write(json.dumps(event) + '\n')


class Verdicts(unittest.TestCase):
    def test_missing_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            result = summarize(directory)
        self.assertEqual(result['verdict'], 'missing_summary')

    def test_never_started_is_not_zero_feedback(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, {'observation_started': False, 'stop_reason': 'waiting_timeout',
                              'accepted': 0, 'waiting_rejected': 3})
            result = summarize(directory)
        self.assertEqual(result['verdict'], 'never_started')

    def test_observed_empty_window(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, {'observation_started': True, 'started_by': 'manual_enter',
                              'stop_reason': 'duration_limit', 'accepted': 0})
            result = summarize(directory)
        self.assertEqual(result['verdict'], 'observed_empty')

    def test_blocked_without_reasons_asks_for_diagnostics(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, {'observation_started': True, 'accepted': 3888,
                              'pcm_blocked': 3882, 'pcm_observed': 0})
            result = summarize(directory)
        self.assertEqual(result['verdict'], 'blocked_without_reasons')

    def test_blocked_with_reason_distribution(self):
        events = [{'kind': 'pcm_diagnostic', 'reason': 'unregistered_slot'},
                  {'kind': 'pcm_diagnostic', 'reason': 'unregistered_slot'},
                  {'kind': 'pcm_diagnostic', 'reason': 'registry_busy'},
                  {'kind': 'pcm_diagnostic', 'reason': 'not-a-known-reason'}]
        with tempfile.TemporaryDirectory() as directory:
            write(directory, {'observation_started': True, 'accepted': 3888,
                              'pcm_blocked': 3882, 'pcm_observed': 0,
                              'pcm_diagnostic_samples': {'unregistered_slot': 2, 'registry_busy': 1}},
                  events)
            result = summarize(directory)
        self.assertEqual(result['verdict'], 'rejected_with_reasons')
        self.assertEqual(result['diagnostic_reasons'],
                         {'unregistered_slot': 2, 'registry_busy': 1})
        self.assertIn('unregistered_slot', render_text(result))

    def test_pcm_observed_reports_recording_continuity(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, {'observation_started': True, 'accepted': 100,
                              'pcm_blocked': 0, 'pcm_observed': 99, 'pcm_nonzero_packets': 98,
                              'pcm_peak_left': 20000, 'pcm_peak_right': 21000,
                              'pcm_recording': {'frames': 48000, 'bytes': 192000,
                                                'continuous_sequences': True, 'gaps': [],
                                                'rejected': 0, 'limited_packets': 0,
                                                'path': 'haptics.s16le'}})
            result = summarize(directory)
        self.assertEqual(result['verdict'], 'pcm_observed')
        self.assertEqual(result['recording']['continuous_sequences'], True)
        self.assertEqual(result['counts']['pcm_nonzero_packets'], 98)

    def test_legacy_feedback_only(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, {'observation_started': True, 'accepted': 5, 'grip': 5,
                              'pcm_blocked': 0, 'pcm_observed': 0})
            result = summarize(directory)
        self.assertEqual(result['verdict'], 'other_feedback_only')


class Diagnosis(unittest.TestCase):
    def test_unregistered_without_registration_is_top_hypothesis(self):
        hints = diagnose(['unregistered_slot'] * 50)
        self.assertTrue(hints)
        self.assertEqual(hints[0]['confidence'], 90)
        self.assertIn('registerPcmSlot likely never succeeded', hints[0]['hypothesis'])

    def test_reset_before_registration_hypothesis(self):
        hints = diagnose(['session_reset', 'slot_registered', 'unregistered_slot'])
        scores = {h['confidence'] for h in hints}
        self.assertIn(70, scores)

    def test_ambiguous_and_sequence_and_busy_signals(self):
        self.assertTrue(any(h['confidence'] == 65 for h in diagnose(['ambiguous_slot'])))
        self.assertTrue(any(h['confidence'] == 55 for h in diagnose(['duplicate_sequence'])))
        self.assertTrue(any(h['confidence'] == 45 for h in diagnose(['registry_busy'])))
        self.assertTrue(any(h['confidence'] == 40 for h in diagnose(['receiver_unavailable'])))
        self.assertTrue(any(h['confidence'] == 30 for h in diagnose(['unknown_removal'])))

    def test_ranked_descending_and_empty(self):
        hints = diagnose(['unregistered_slot', 'ambiguous_slot', 'registry_busy'])
        scores = [h['confidence'] for h in hints]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual(diagnose([]), [])

    def test_registered_but_no_pcm_is_not_a_rejection(self):
        events = [{'kind': 'pcm_diagnostic', 'reason': 'slot_registered'}]
        with tempfile.TemporaryDirectory() as directory:
            write(directory, {'observation_started': True, 'accepted': 0,
                              'pcm_blocked': 0, 'pcm_observed': 0,
                              'pcm_diagnostic_samples': {'slot_registered': 1}}, events)
            result = summarize(directory)
        self.assertEqual(result['verdict'], 'registered_but_no_pcm')
        self.assertEqual(result['rejection_reasons'], {})
        self.assertTrue(result['registered'])

    def test_informational_reasons_with_legacy_feedback_stay_other_feedback(self):
        events = [{'kind': 'pcm_diagnostic', 'reason': 'slot_registered'}]
        with tempfile.TemporaryDirectory() as directory:
            write(directory, {'observation_started': True, 'accepted': 5, 'grip': 5,
                              'pcm_blocked': 0, 'pcm_observed': 0,
                              'pcm_diagnostic_samples': {'slot_registered': 1}}, events)
            result = summarize(directory)
        self.assertEqual(result['verdict'], 'other_feedback_only')
        self.assertEqual(result['rejection_reasons'], {})

    def test_mixed_registration_and_rejection_is_rejection(self):
        events = [{'kind': 'pcm_diagnostic', 'reason': 'slot_registered'},
                  {'kind': 'pcm_diagnostic', 'reason': 'unregistered_slot'},
                  {'kind': 'pcm_diagnostic', 'reason': 'unregistered_slot'}]
        with tempfile.TemporaryDirectory() as directory:
            write(directory, {'observation_started': True, 'accepted': 10,
                              'pcm_blocked': 9, 'pcm_observed': 0,
                              'pcm_diagnostic_samples': {'slot_registered': 1, 'unregistered_slot': 2}}, events)
            result = summarize(directory)
        self.assertEqual(result['verdict'], 'rejected_with_reasons')
        self.assertEqual(result['rejection_reasons'], {'unregistered_slot': 2})

    def test_summary_exposes_order_and_diagnosis(self):
        events = [{'kind': 'pcm_diagnostic', 'reason': 'session_reset'},
                  {'kind': 'pcm_diagnostic', 'reason': 'unregistered_slot'},
                  {'kind': 'pcm_diagnostic', 'reason': 'unregistered_slot'}]
        with tempfile.TemporaryDirectory() as directory:
            write(directory, {'observation_started': True, 'accepted': 10,
                              'pcm_blocked': 8, 'pcm_observed': 0,
                              'pcm_diagnostic_samples': {'session_reset': 1, 'unregistered_slot': 2}},
                  events)
            result = summarize(directory)
        self.assertEqual(result['diagnostic_order'],
                         ['session_reset', 'unregistered_slot', 'unregistered_slot'])
        self.assertTrue(result['diagnosis'])
        self.assertIn('根因假设', render_text(result))


class Adaptive(unittest.TestCase):
    def test_adaptive_preview_aggregated_per_character_and_level(self):
        events = [
            {'kind': 'adaptive', 'trigger_preview': {'left': {'character': 'weapon', 'level': 0.5},
                                                     'right': {'character': 'off', 'level': 0.0}}},
            {'kind': 'adaptive', 'trigger_preview': {'left': {'character': 'weapon', 'level': 1.0},
                                                     'right': {'character': 'vibration', 'level': 0.25}}},
            {'kind': 'adaptive', 'trigger_preview_error': 'invalid adaptive left_hex'},
        ]
        with tempfile.TemporaryDirectory() as directory:
            write(directory, {'observation_started': True, 'accepted': 3, 'adaptive': 3,
                              'pcm_blocked': 0, 'pcm_observed': 0}, events)
            result = summarize(directory)
            text = render_text(result)
        adaptive = result['adaptive']
        self.assertEqual(adaptive['characters'], {'weapon': 2, 'off': 1, 'vibration': 1})
        self.assertEqual(adaptive['max_level'], {'left_max_level': 1.0, 'right_max_level': 0.25})
        self.assertEqual(adaptive['error_count'], 1)
        self.assertIn('自适应扳机预览', text)

    def test_render_peak_estimate_is_capped_and_assumes_pressed(self):
        events = [
            {'kind': 'adaptive', 'trigger_preview': {'left': {'character': 'vibration', 'level': 1.0},
                                                     'right': {'character': 'vibration', 'level': 0.5}}},
            {'kind': 'adaptive', 'trigger_preview': {'left': {'character': 'vibration', 'level': 0.25},
                                                     'right': {'character': 'off', 'level': 0.0}}},
        ]
        with tempfile.TemporaryDirectory() as directory:
            write(directory, {'observation_started': True, 'accepted': 2, 'adaptive': 2,
                              'pcm_blocked': 0, 'pcm_observed': 0}, events)
            result = summarize(directory)
            text = render_text(result)
        est = result['adaptive']['render_peak_estimate']
        from safety_limits import SAMPLE_CAP
        self.assertEqual(est, {'left': SAMPLE_CAP, 'right': SAMPLE_CAP / 2})
        self.assertLessEqual(max(est.values()), SAMPLE_CAP)
        self.assertIn('render_peak_estimate', text)


class LogTruncation(unittest.TestCase):
    def test_normal_summary_event_is_not_truncation(self):
        events = [{'kind': 'grip', 'event': 'moonlight_feedback'},
                  {'event': 'observer_summary', 'status': 'finished'}]
        with tempfile.TemporaryDirectory() as directory:
            write(directory, {'observation_started': True, 'accepted': 1, 'events_log_omitted': 0,
                              'pcm_blocked': 0, 'pcm_observed': 0}, events)
            result = summarize(directory)
            text = render_text(result)
        self.assertFalse(result['log_truncated'])
        self.assertNotIn('1 MiB', text)

    def test_omitted_lines_reports_truncation(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, {'observation_started': True, 'accepted': 1, 'events_log_omitted': 12,
                              'pcm_blocked': 0, 'pcm_observed': 0}, [{'kind': 'grip'}])
            result = summarize(directory)
            text = render_text(result)
        self.assertTrue(result['log_truncated'])
        self.assertIn('1 MiB', text)


class Scan(unittest.TestCase):
    def test_scan_orders_by_name_and_aggregates_verdicts(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            # Out-of-order creation; scan sorts by directory name (timestamp-like).
            write(root / 'pcm-observation-20261207T150000Z-a', {'observation_started': True, 'accepted': 5, 'grip': 5,
                                                               'pcm_blocked': 0, 'pcm_observed': 0})
            write(root / 'pcm-observation-20261207T160000Z-b', {'observation_started': True, 'accepted': 100,
                                                               'pcm_blocked': 0, 'pcm_observed': 99})
            write(root / 'pcm-observation-20261207T140000Z-c', {'observation_started': False, 'stop_reason': 'waiting_timeout'})
            result = scan(root)
        self.assertEqual(result['sessions'], 3)
        names = [row['directory'] for row in result['rows']]
        self.assertEqual(names, sorted(names))
        self.assertEqual(result['verdict_counts'],
                         {'other_feedback_only': 1, 'pcm_observed': 1, 'never_started': 1})
        self.assertEqual(result['worst_verdict'], 'never_started')

    def test_scan_empty_and_render(self):
        with tempfile.TemporaryDirectory() as root:
            result = scan(root)
            text = render_scan(result)
        self.assertEqual(result['sessions'], 0)
        self.assertIsNone(result['worst_verdict'])
        self.assertIn('会话数: 0', text)


if __name__ == '__main__':
    unittest.main()
