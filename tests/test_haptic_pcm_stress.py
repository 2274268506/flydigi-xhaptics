# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic waveform stress for the offline mapping and gain advice.

No recording, controller, socket or motor access. These are arithmetic and
signal-shape properties, not tactile-quality or hardware acceptance.
"""
import json
import math
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import subprocess
import sys as _sys
import tempfile

from convert_haptic_pcm import (resample, source_stats, make_sample, GAIN_PRESETS, compare_presets,
                                quantization_stats, recommend_preset)
from haptic_gain_advice import advise, advise_from_summary

SR = 48000
UNIVERSAL = round(0.06 / 1.1, 4)   # ~0.0545: safe even for full-scale input after filter margin


def sine(amplitude, freq, seconds=1, phase=0.0):
    return [round(32768 * amplitude * math.sin(2 * math.pi * freq * i / SR + phase))
            for i in range(seconds * SR)]


def stereo(left, right=None):
    return list(zip(left, left if right is None else right))


def rms_of(out):
    values = [l for l, _ in out[20:-20]]
    return math.sqrt(sum(v * v for v in values) / len(values))


class Stress(unittest.TestCase):
    def test_silence_stays_exact_zero(self):
        out, metrics = resample([(0, 0)] * 4800, 0.03)
        self.assertTrue(all(l == 0 and r == 0 for l, r in out))
        self.assertEqual(metrics['clipped_channel_samples'], 0)

    def test_full_scale_sine_safe_at_universal_gain(self):
        for freq in (80, 160, 300):
            out, metrics = resample(stereo(sine(1.0, freq)), UNIVERSAL)
            self.assertLessEqual(metrics['output_peak'], 0.06, f'{freq}Hz over cap')
            self.assertEqual(metrics['clipped_channel_samples'], 0, f'{freq}Hz clipped')
            self.assertGreater(metrics['output_peak'], 0.04)   # uses most of the range

    def test_full_scale_clips_above_universal_margin(self):
        # Demonstrates why a content-agnostic ceiling stays below cap: gain=0.06
        # on a full-scale source plus FIR overshoot clips.
        _, metrics = resample(stereo(sine(1.0, 80)), 0.06)
        self.assertGreater(metrics['clipped_channel_samples'], 0)
        self.assertEqual(metrics['output_peak'], 0.06)

    def test_transient_decay_no_clip_at_universal(self):
        left = [round(32768 * math.exp(-i / 3000) * math.sin(2 * math.pi * 120 * i / SR))
                for i in range(2 * SR)]
        _, metrics = resample(stereo(left), UNIVERSAL)
        self.assertLessEqual(metrics['output_peak'], 0.06)
        self.assertEqual(metrics['clipped_channel_samples'], 0)

    def test_burst_with_long_silence_keeps_silence_quiet(self):
        left = sine(0.8, 90)[:SR // 5] + [0] * (SR * 7 // 10)   # 200ms tone, 700ms silence
        out, metrics = resample(stereo(left), 0.05)
        self.assertLessEqual(metrics['output_peak'], 0.06)
        tone_peak = max(abs(l) for l, _ in out[:150]) or 1.0
        deep = out[400:500]   # deep inside the 700ms silence tail
        self.assertTrue(all(abs(l) < 0.02 * tone_peak for l, _ in deep))

    def test_dc_offset_passes_not_removed(self):
        out, metrics = resample(stereo([3000] * 4800), 0.05)
        self.assertLessEqual(metrics['output_peak'], 0.06)
        self.assertEqual(metrics['clipped_channel_samples'], 0)
        interior = out[20:-20]
        mean = sum(l for l, _ in interior) / len(interior)
        self.assertAlmostEqual(mean, (3000 / 32768) * 0.05, places=3)

    def test_left_right_asymmetry_and_sign_preserved(self):
        left = sine(0.6, 100)
        right = [v // 2 for v in left]
        out, _ = resample(stereo(left, right), 0.05)
        interior = out[20:-20]
        left_peak = max(abs(l) for l, _ in interior)
        right_peak = max(abs(r) for _, r in interior)
        self.assertAlmostEqual(right_peak / left_peak, 0.5, places=1)
        strong = [(l, r) for l, r in interior if abs(l) > 0.01]
        self.assertTrue(strong)
        self.assertTrue(all((r >= 0) == (l >= 0) for l, r in strong))

    def test_band_edge_passes_and_alias_rejected(self):
        low, _ = resample(stereo(sine(0.6, 80)), 0.05)
        edge, _ = resample(stereo(sine(0.6, 330)), 0.05)
        high, _ = resample(stereo(sine(0.6, 4000)), 0.05)
        low_rms, edge_rms, high_rms = rms_of(low), rms_of(edge), rms_of(high)
        self.assertGreater(edge_rms, low_rms * 0.5)
        self.assertLess(high_rms, low_rms * 0.01)

    def test_gain_advice_for_150033(self):
        directory = ROOT / 'evidence' / 'pcm-observation-20261207T150033.748559Z-e61892926f75' / 'summary.json'
        result = advise_from_summary(json.loads(directory.read_text())) if directory.exists() else advise(22542)
        self.assertEqual(result['peak_int16'], 22542)
        self.assertAlmostEqual(result['recommended_gain'], 0.0634, places=3)
        self.assertLess(result['recommended_gain'], result['theoretical_no_clip_gain'])
        self.assertEqual(result['universal_safe_gain_max'], UNIVERSAL)
        # Content-specific recommendation exceeds the universal ceiling, so it
        # only holds while the scene stays near the observed peak.
        self.assertTrue(result['recommended_exceeds_universal_safe'])
        self.assertEqual(result['content_specific_gain_ceiling'], UNIVERSAL)

    def test_advise_rejects_bad_peak(self):
        for bad in (0, -1, 40000, float('nan')):
            with self.assertRaises(ValueError):
                advise(bad)


class Presets(unittest.TestCase):
    def test_preset_values(self):
        self.assertEqual(GAIN_PRESETS['legacy'], 0.03)
        self.assertEqual(GAIN_PRESETS['universal_safe'], round(0.06 / 1.1, 4))
        self.assertEqual(GAIN_PRESETS['content_150033'], 0.0634)

    def cli(self, *args):
        return subprocess.run([_sys.executable, str(ROOT / 'tools/convert_haptic_pcm.py'), *args],
                              capture_output=True, text=True)

    def test_verify_only_preset_choice(self):
        with tempfile.TemporaryDirectory() as directory:
            rec = make_sample(Path(directory) / 'rec', seconds=1, freq=60)
            legacy = json.loads(self.cli('--recording', str(rec), '--verify-only', '--gain-preset', 'legacy').stdout)
            content = json.loads(self.cli('--recording', str(rec), '--verify-only',
                                         '--gain-preset', 'content_150033').stdout)
        self.assertEqual(legacy['gain']['gain_preset'], 'legacy')
        self.assertEqual(legacy['gain']['gain'], 0.03)
        self.assertEqual(content['gain']['gain_preset'], 'content_150033')
        self.assertAlmostEqual(content['gain']['gain'], 0.0634, places=4)
        self.assertFalse(content['gain']['projection']['clamped'])

    def test_gain_and_preset_are_mutually_exclusive(self):
        with tempfile.TemporaryDirectory() as directory:
            rec = make_sample(Path(directory) / 'rec')
            result = self.cli('--recording', str(rec), '--verify-only', '--gain', '0.05', '--gain-preset', 'legacy')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('either --gain or --gain-preset', result.stderr)

    def test_recommend_near_peak_prefers_content_without_clip(self):
        result = recommend_preset(stereo(sine(0.7, 90)))
        self.assertFalse(result['all_presets_clip'])
        self.assertEqual(result['recommended_preset'], 'content_150033')
        self.assertEqual(result['clipped_channel_samples'], 0)
        self.assertIsNone(result['warning'])

    def test_recommend_full_scale_excludes_clipping_content(self):
        result = recommend_preset(stereo(sine(1.0, 80)))
        self.assertFalse(result['all_presets_clip'])
        self.assertNotEqual(result['recommended_preset'], 'content_150033')
        self.assertEqual(result['clipped_channel_samples'], 0)

    def test_recommend_warns_when_every_preset_clips(self):
        result = recommend_preset(stereo(sine(1.0, 80)), presets={'hot': 0.9})
        self.assertTrue(result['all_presets_clip'])
        self.assertEqual(result['recommended_preset'], 'hot')
        self.assertIsNotNone(result['warning'])
        self.assertGreater(result['clipped_channel_samples'], 0)

    def test_compare_presets_levels_and_clipping_tradeoff(self):
        # Use a near-peak synthetic clip so higher gain uses more levels.
        left = sine(0.7, 90)
        table = compare_presets(stereo(left))['presets']
        self.assertEqual(set(table), {'legacy', 'universal_safe', 'content_150033'})
        legacy = table['legacy']['quantization']['levels_used']
        universal = table['universal_safe']['quantization']['levels_used']
        content = table['content_150033']['quantization']['levels_used']
        self.assertLessEqual(legacy, universal)
        self.assertLessEqual(universal, content)
        # Legacy gain with a 0.7 source must not clip; content stays <=cap too.
        self.assertEqual(table['legacy']['clipped_channel_samples'], 0)
        self.assertLessEqual(table['content_150033']['output_peak'], 0.06)

    def test_streaming_preset_comparison_matches_list_reference(self):
        import convert_haptic_pcm as converter
        with tempfile.TemporaryDirectory(prefix='preset-stream-') as directory:
            recording = make_sample(Path(directory)/'recording', seconds=1, freq=91, amplitude=.72)
            listed, _ = converter.load_recording(recording)
            streamed, _ = converter.load_recording_source(recording)
            expected = converter.compare_presets(listed)
            actual = converter.compare_presets(streamed)
        self.assertEqual(actual, expected)

    def test_streaming_preset_comparison_filters_once(self):
        import convert_haptic_pcm as converter

        class Reiterable:
            def __init__(self, data):
                self.data = data
                self.iterations = 0
            def __len__(self):
                return len(self.data)
            def __iter__(self):
                self.iterations += 1
                return iter(self.data)

        source = Reiterable(stereo(sine(.65, 88)))
        expected = converter.source_stats(source)
        self.assertEqual(source.iterations, 1)
        converter.compare_presets(source)
        self.assertEqual(source.iterations, 3)  # one source-stat pass + one shared FIR pass

    def test_custom_gain_above_cap_is_clamped_not_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            rec = make_sample(Path(directory) / 'rec', amplitude=1.0)
            out_dir = Path(directory) / 'out'
            json.loads(self.cli('--recording', str(rec), '--out', str(out_dir), '--gain', '0.07').stdout)
            mapping = json.loads((out_dir / 'mapping.json').read_text())
        self.assertEqual(mapping['gain']['gain'], 0.07)
        self.assertLessEqual(mapping['output_peak'], 0.06)



class FirEquivalence(unittest.TestCase):
    """filter_pairs must match the original per-tap bounds-checked reference bit-for-bit."""

    @staticmethod
    def _reference(samples):
        import convert_haptic_pcm as c
        kernel = c._fir_kernel()
        half = len(kernel) // 2
        count = len(samples)
        filtered = []
        for center in range(0, count, 48):
            pair = []
            for channel in (0, 1):
                value = 0.0
                for i, weight in enumerate(kernel):
                    index = center + i - half
                    if 0 <= index < count:
                        value += weight * samples[index][channel]
                pair.append(value / 32768.0)
            filtered.append(tuple(pair))
        return filtered

    def test_bit_identical_on_mixed_signal_and_edges(self):
        import convert_haptic_pcm as c
        import math
        import random
        rnd = random.Random(7)
        for n in (1, 47, 48, 49, 480, 4800):
            samples = [(int(9000 * math.sin(i * .07) + rnd.gauss(0, 300)),
                        int(-7000 * math.sin(i * .02))) for i in range(n)]
            self.assertEqual(c.filter_pairs(samples), self._reference(samples), n)

if __name__ == '__main__':
    unittest.main()
