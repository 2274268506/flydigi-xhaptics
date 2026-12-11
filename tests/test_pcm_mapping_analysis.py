# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline filter-candidate analysis checks; no playback or device access."""
import math
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
from analyze_pcm_mapping import (analyze_recordings, fir_kernel, response_metrics,
                                 _convolve_centres, edge_truncation_metrics,
                                 _convolve_global_centres, transient_response_metrics,
                                 RATE_IN, TAPS)
from convert_haptic_pcm import CAP, make_sample


class MappingAnalysis(unittest.TestCase):
    def test_current_kernel_response_matches_known_edges(self):
        report = response_metrics(fir_kernel(350), 350)
        self.assertEqual(report['taps'], 769)
        self.assertEqual(report['group_delay_ms'], 8.0)
        self.assertAlmostEqual(report['magnitude_db_at_hz']['250'], 0.0, delta=0.1)
        self.assertAlmostEqual(report['magnitude_db_at_hz']['350'], -6.0, delta=0.15)
        self.assertLess(report['magnitude_db_at_hz']['500'], -55)

    def test_fft_convolution_matches_existing_streaming_filter(self):
        import convert_haptic_pcm as converter
        rng = np.random.default_rng(7)
        block = rng.integers(-20000, 20000, size=(RATE_IN, 2), dtype=np.int16)
        expected = converter.filter_pairs([tuple(map(int, row)) for row in block])
        actual = _convolve_centres(block, fir_kernel(350))
        self.assertTrue(np.allclose(np.asarray(expected), actual, atol=2e-15, rtol=0))

    def test_global_centre_fft_matches_filter_and_counts_terminal_frame_once(self):
        import convert_haptic_pcm as converter
        rng = np.random.default_rng(19)
        source = rng.integers(-18000, 18000, size=(50003, 2), dtype=np.int16)
        centres = np.arange((len(source) + 47)//48, dtype=np.int64) * 48
        actual = _convolve_global_centres(source, len(source), centres, fir_kernel(350))
        expected = np.asarray(converter.filter_pairs([tuple(map(int, row)) for row in source]))
        self.assertEqual(len(actual), (len(source)+47)//48)
        self.assertTrue(np.allclose(actual, expected, atol=2e-15, rtol=0))

    def test_report_compares_candidates_without_claiming_default_change(self):
        with tempfile.TemporaryDirectory(prefix='pcm-analysis-') as directory:
            recording = make_sample(Path(directory)/'recording', seconds=2, freq=330, amplitude=.8)
            report = analyze_recordings([recording], recording)
        self.assertTrue(report['current_mapping']['runtime_default_unchanged'])
        self.assertEqual(report['cutoff_candidates_hz'], [350, 375, 400])
        self.assertEqual(report['saved_content']['recordings_accepted'], 1)
        self.assertGreater(report['saved_content']['complete_one_second_windows'], 0)
        self.assertEqual(set(report['mapped_output_candidates']), {'350', '375', '400'})
        expected_channels = ((2*48000 + 47)//48) * 2
        for row in report['mapped_output_candidates'].values():
            self.assertEqual(row['0.03']['channel_samples'], expected_channels)
            self.assertEqual(row['0.0545']['channel_samples'], expected_channels)
        self.assertTrue(all(float(gain) in (.03, .0545) for row in report['mapped_output_candidates'].values()
                            for gain in row))
        self.assertIn('no actuator frequency-response calibration', report['limits'])

    def test_short_recording_tail_is_included_in_band_analysis(self):
        with tempfile.TemporaryDirectory(prefix='pcm-analysis-short-') as directory:
            recording = make_sample(Path(directory)/'short', seconds=2, freq=330, amplitude=.8)
            # Keep only 0.5 s while producing a fully indexed, continuous fixture.
            import convert_haptic_pcm as converter
            samples, _ = converter.load_recording(recording)
            from haptic_pcm_record import PcmRecorder, HEADER
            import os, struct
            short = Path(directory)/'short-half'
            recorder = PcmRecorder(short, 1)
            for sequence in range(100):
                frames = samples[sequence*240:(sequence+1)*240]
                payload = b''.join(struct.pack('<hh', *pair) for pair in frames)
                stamp = 1_000_000_000 + sequence * 5_000_000
                raw = HEADER.pack(b'XHPC', 1, 0, 240, 1, sequence, 1, stamp) + payload
                recorder.add(raw, os.getuid(), 1, 0, stamp + 1_000_000)
            recorder.close()
            report = analyze_recordings([short], representative=None)
        self.assertEqual(report['saved_content']['recordings_accepted'], 1)
        self.assertEqual(report['saved_content']['analyzed_frames'], 24000)
        self.assertEqual(report['saved_content']['complete_one_second_windows'], 0)
        self.assertTrue(report['saved_content']['partial_tail_windows_included'])
        self.assertGreater(report['saved_content']['band_power_fraction']['300-350Hz'], 0.1)

    def test_edge_truncation_report_is_synthetic_and_bounded(self):
        report = edge_truncation_metrics()
        fixtures = report['fixtures']
        self.assertTrue(report['synthetic_only'])
        self.assertEqual(report['edge_window_ms'], 8)
        self.assertGreater(fixtures['first_frame_impulse']['first_8ms_peak'], 0)
        self.assertGreater(fixtures['interior_impulse']['peak'], 0)
        self.assertTrue(all(row['peak'] <= CAP for row in fixtures.values()))
        self.assertIn('not proof of real recording truncation', report['interpretation'])

    def test_synthetic_burst_reports_prering_and_stop_tail_for_all_candidates(self):
        report = transient_response_metrics()
        self.assertTrue(report['synthetic_only'])
        self.assertEqual(report['burst']['start_ms'], 200)
        self.assertEqual(report['burst']['stop_ms'], 220)
        self.assertEqual(set(report['metrics']), {'350', '375', '400'})
        for row in report['metrics'].values():
            self.assertGreater(row['pre_ringing_peak_8ms'], 0)
            self.assertGreater(row['post_stop_peak_8ms'], 0)
            self.assertLessEqual(row['max_abs_sample'], CAP)
            self.assertEqual(row['clipped_channel_samples'], 0)
        self.assertIn('not a motor', report['interpretation'])

    def test_candidate_gain_outputs_remain_within_existing_cap(self):
        # Guard only the analysis metric's policy statement; candidate mapping
        # is calculated with the same existing CAP, without changing it.
        self.assertEqual(CAP, .06)
        for cutoff in (350, 375, 400):
            self.assertEqual(len(fir_kernel(cutoff)), TAPS)

    def test_invalid_cutoff_list_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'start with the current 350'):
            analyze_recordings([], cutoffs=(375, 400))


if __name__ == '__main__':
    unittest.main()
