# SPDX-License-Identifier: GPL-3.0-or-later
import json
from pathlib import Path
import sys
import unittest
import os

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from live_grip import drain_voice
from voice_gate import VoiceGate, voice_gain


class Gain(unittest.TestCase):
    def test_reference_curve(self):
        self.assertEqual(voice_gain(0.0), 1.0)
        self.assertEqual(voice_gain(0.35), 1.0)          # start
        self.assertAlmostEqual(voice_gain(0.475), 1 - 0.5 * 0.85)  # midpoint
        self.assertAlmostEqual(voice_gain(0.6), 0.15)    # full
        self.assertAlmostEqual(voice_gain(1.0), 0.15)

    def test_validation(self):
        for value in (-0.1, 1.1, float('nan')):
            with self.assertRaises(ValueError):
                voice_gain(value)
        with self.assertRaises(ValueError):
            voice_gain(0.5, p_voice_start=0.7, p_voice_full=0.3)


class Gate(unittest.TestCase):
    def test_stalled_feed_releases_and_requires_fresh_confirmation(self):
        gate = VoiceGate(stale_seconds=0.25)
        gate.apply(0.9, now=1.0)
        gate.apply(0.9, now=1.01)
        self.assertAlmostEqual(gate.gain_at(1.2), 0.15)
        self.assertEqual(gate.gain_at(1.3), 1.0)
        self.assertEqual(gate.gain_at(1.4), 1.0)
        self.assertEqual(gate.stale_releases, 1)
        self.assertEqual(gate.apply(0.9, now=1.41), 1.0)
        self.assertAlmostEqual(gate.apply(0.9, now=1.42), 0.15)

    def test_eof_and_read_error_release_actual_pipe_gate(self):
        read_fd, write_fd = os.pipe()
        os.set_blocking(read_fd, False)
        gate = VoiceGate(fd=read_fd, confirm_windows=1)
        try:
            os.write(write_fd, b'{"p_voice":0.9}\n')
            drain_voice(gate, 1.0)
            self.assertAlmostEqual(gate.gain_at(1.01), 0.15)
            os.close(write_fd)
            write_fd = None
            drain_voice(gate, 1.02)
            self.assertEqual(gate.current_gain, 1)
            self.assertTrue(gate.eof)
            self.assertEqual(gate.feed_end_reason, 'eof')
        finally:
            os.close(read_fd)
            if write_fd is not None: os.close(write_fd)
        bad = VoiceGate(fd=read_fd, confirm_windows=1)
        bad.apply(0.9, now=2.0)
        drain_voice(bad, 2.01)
        self.assertEqual(bad.current_gain, 1)
        self.assertTrue(bad.feed_end_reason.startswith('read_error:'))

    def test_producer_timestamp_discards_stale_future_and_reordered_scores(self):
        gate = VoiceGate(confirm_windows=1)
        gate.feed(b'{"p_voice":0.9,"monotonic_ns":1000000000}\n', 1.01)
        self.assertAlmostEqual(gate.gain_at(1.02), 0.15)
        gate.feed(b'{"p_voice":0.9,"monotonic_ns":990000000}\n', 1.03)
        self.assertEqual(gate.stale_lines, 1)
        gate.feed(b'{"p_voice":0.9,"monotonic_ns":1000000000}\n', 1.5)
        self.assertEqual(gate.stale_lines, 2)
        self.assertEqual(gate.gain_at(1.5), 1)
        gate.feed(b'{"p_voice":0.9,"monotonic_ns":3000000000}\n', 1.51)
        self.assertEqual(gate.future_lines, 1)
        self.assertEqual(gate.current_gain, 1)

    def test_invalid_events_do_not_refresh_suppression_lease(self):
        gate = VoiceGate(confirm_windows=1)
        gate.feed(b'{"p_voice":0.9}\n', 1.0)
        for raw in (b'{"p_voice":NaN}\n', b'{"p_voice":true}\n', b'{"p_voice":"0.9"}\n',
                    b'{"p_voice":0.9,"monotonic_ns":false}\n'):
            gate.feed(raw, 1.1)
        self.assertEqual(gate.invalid_lines, 4)
        self.assertEqual(gate.gain_at(1.26), 1)

    def test_confirm_hysteresis(self):
        gate = VoiceGate(confirm_windows=2, hold_windows=1)
        self.assertEqual(gate.apply(0.6), 1.0)  # first window: not yet confirmed
        self.assertAlmostEqual(gate.apply(0.6), 0.15)  # second window confirms
        self.assertTrue(gate.engaged)

    def test_hold_after_voice_ends(self):
        gate = VoiceGate(confirm_windows=2, hold_windows=1)
        gate.apply(0.6)
        gate.apply(0.6)
        self.assertAlmostEqual(gate.apply(0.0), 0.15)  # held during first quiet window
        self.assertEqual(gate.apply(0.0), 1.0)  # released after hold window
        self.assertFalse(gate.engaged)

    def test_below_start_never_engages(self):
        gate = VoiceGate(confirm_windows=2, hold_windows=1)
        for _ in range(5):
            self.assertEqual(gate.apply(0.2), 1.0)
        self.assertFalse(gate.engaged)

    def test_json_lines_feed(self):
        gate = VoiceGate(confirm_windows=1, hold_windows=0)
        gate.feed(b'{"p_voice":0.6}\n', 1.0)
        self.assertAlmostEqual(gate.current_gain, 0.15)
        gate.feed(b'not json\n{"voice":0.6}\n', 1.0)
        self.assertEqual(gate.invalid_lines, 1)
        self.assertEqual(gate.updates, 2)

    def test_validation(self):
        with self.assertRaises(ValueError):
            VoiceGate(confirm_windows=0)
        with self.assertRaises(ValueError):
            VoiceGate(hold_windows=-1)


if __name__ == '__main__':
    unittest.main()
