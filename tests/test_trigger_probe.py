# SPDX-License-Identifier: GPL-3.0-or-later
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from trigger_probe import ROUTES, pulse_frames
from safety_limits import SAMPLE_CAP  # noqa: E402
from trigger_route import BOTH, LEFT, RIGHT, encode, frame_allowed


class PulseFrames(unittest.TestCase):
    def test_count_and_bounds(self):
        frames, count = pulse_frames('both', 0.3, 80.0, 0.06)
        self.assertEqual(count, round(0.3 / 0.008))
        self.assertEqual(len(frames), count)
        self.assertTrue(all(len(frame) == 32 for frame in frames))
        self.assertEqual(pulse_frames('left', 0.1, 20.0, 0.01)[1], round(0.1 / 0.008))
        self.assertEqual(pulse_frames('right', 2.0, 400.0, 0.06)[1], 250)

    def test_route_bits_and_neutral_grips(self):
        for side, route in ROUTES.items():
            frames, _ = pulse_frames(side, 0.2, 80.0, 0.05)
            for frame in frames:
                report = b'\0' + frame
                self.assertTrue(frame_allowed(report), side)
                body = report[1:]
                self.assertEqual(body[4] & 0x03, route)
                self.assertTrue(body[4] & 0x04)
                for index in range(5, 29, 3):
                    self.assertEqual(body[index + 1], 128)
                    self.assertEqual(body[index + 2], 128)

    def test_trigger_column_is_bounded_and_nonzero(self):
        frames, _ = pulse_frames('both', 0.3, 80.0, 0.06)
        trigger_bytes = [report[1:][5 + index * 3]
                         for report in (b'\0' + frame for frame in frames)
                         for index in range(8)]
        self.assertTrue(any(value != 128 for value in trigger_bytes))
        self.assertTrue(all(abs(value - 128) <= 8 for value in trigger_bytes))

    def test_side_routes_match_reference_enum(self):
        self.assertEqual((LEFT, RIGHT, BOTH), (0, 1, 2))
        self.assertEqual(ROUTES, {'left': LEFT, 'right': RIGHT, 'both': BOTH})

    def test_high_amplitude_requires_explicit_cap(self):
        with self.assertRaises(ValueError):
            pulse_frames('both', 0.3, 130.0, 0.2)
        frames, _ = pulse_frames('both', 0.3, 130.0, 0.2, max_amplitude=0.2)
        for frame in frames:
            self.assertTrue(frame_allowed(b'\0' + frame, trigger_cap=0.2))
            self.assertTrue(frame_allowed(b'\0' + frame))                   # within the global runtime cap
            self.assertFalse(frame_allowed(b'\0' + frame, trigger_cap=0.06))  # but not within the probe's own default 0.06
        with self.assertRaises(ValueError):
            pulse_frames('both', 0.3, 130.0, 0.2, max_amplitude=0.25)
        with self.assertRaises(ValueError):
            pulse_frames('both', 0.3, 130.0, 0.21, max_amplitude=0.2)

    def test_trigger_cap_does_not_raise_grip_cap(self):
        frame = encode([(SAMPLE_CAP * 1.5, 0.0)] * 8, BOTH, [0.1] * 8)      # grip above the cap
        self.assertFalse(frame_allowed(b'\0' + frame, trigger_cap=0.2))
        frame = encode([(0.2, 0.0)] * 8, BOTH, [0.1] * 8)
        self.assertFalse(frame_allowed(b'\0' + frame, grip_cap=0.1, trigger_cap=0.2))   # a larger trigger cap does not widen the grip cap

    def test_rejects_unsafe_parameters(self):
        for side, seconds, freq, amplitude in (
                ('middle', 0.3, 80, 0.05),
                ('both', 0.0, 80, 0.05), ('both', 2.1, 80, 0.05),
                ('both', 0.3, 10, 0.05), ('both', 0.3, 401, 0.05),
                ('both', 0.3, 80, 0.0), ('both', 0.3, 80, 0.07),
                ('both', float('nan'), 80, 0.05), ('both', 0.3, float('inf'), 0.05)):
            with self.assertRaises(ValueError):
                pulse_frames(side, seconds, freq, amplitude)


if __name__ == '__main__':
    unittest.main()
