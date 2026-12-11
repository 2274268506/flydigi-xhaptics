# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline file/protocol tests, no real speech or hardware acceptance."""
from pathlib import Path
import math
import struct
import sys
import tempfile
import unittest
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from evaluate_voice_gate import evaluate_chunks, evaluate_wav


class Evaluation(unittest.TestCase):
    def test_silence_and_partial_tail_are_explicit(self):
        result = evaluate_chunks([bytes(480 * 4 * 2 + 8)], 48000, 'synthetic')
        self.assertEqual(result['analysis_windows'], 2)
        self.assertEqual(result['partial_tail_bytes_ignored'], 8)
        self.assertEqual(result['gate']['suppressed_fraction'], 0)
        self.assertEqual(result['operator_label'], 'synthetic')

    def test_tone_can_engage_gate_without_claiming_it_is_speech(self):
        raw = struct.pack('<48000f', *(0.9 * math.sin(2 * math.pi * 1500 * i / 48000) for i in range(48000)))
        result = evaluate_chunks([raw], 48000, 'synthetic')
        self.assertGreater(result['gate']['suppressed_fraction'], 0.5)
        self.assertIn('not algorithm', result['label_source'])

    def test_wav_downmix_hash_and_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'stereo.wav'
            with wave.open(str(path), 'wb') as target:
                target.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
                target.writeframes(struct.pack('<hh', 10000, -10000) * 4800)
            result = evaluate_wav(path, 'synthetic', max_seconds=0.02)
            self.assertEqual(result['analysis_windows'], 2)
            self.assertEqual(result['score']['max'], 0)
            self.assertEqual(len(result['input']['sha256']), 64)
            self.assertEqual(result['input']['requested_frame_limit'], 960)
            for seconds in (float('nan'), -1, 601):
                with self.assertRaises(ValueError): evaluate_wav(path, 'synthetic', max_seconds=seconds)


if __name__ == '__main__': unittest.main()
