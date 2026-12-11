#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The runtime sample cap, the wire admission ceiling and the profiles must stay in step. Offline only."""
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import safety_limits as limits  # noqa: E402
from safety_limits import SAMPLE_CAP, WIRE_CEILING, check_cap  # noqa: E402
from trigger_route import BOTH, MUTE, encode, frame_allowed  # noqa: E402
from flydigi import gpa6  # noqa: E402


class Values(unittest.TestCase):
    def test_the_decided_values(self):
        # Changing either number is a safety decision: update this test and the docs with it.
        self.assertEqual(SAMPLE_CAP, 0.30)
        self.assertEqual(WIRE_CEILING, 0.30)

    def test_runtime_cap_never_exceeds_the_wire_ceiling(self):
        self.assertLessEqual(SAMPLE_CAP, WIRE_CEILING)

    def test_importing_with_a_cap_above_the_ceiling_is_refused(self):
        source = (ROOT / 'tools' / 'safety_limits.py').read_text()
        self.assertIn('SAMPLE_CAP = 0.30', source)
        namespace = {}
        with self.assertRaises(ValueError):
            exec(compile(source.replace('SAMPLE_CAP = 0.30', 'SAMPLE_CAP = 0.31', 1), 'safety_limits', 'exec'), namespace)

    def test_check_cap_bounds(self):
        self.assertEqual(check_cap(SAMPLE_CAP), SAMPLE_CAP)
        for bad in (0, -0.1, SAMPLE_CAP * 1.01, float('nan'), float('inf'), True, '0.1', None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                check_cap(bad)


class WireAdmission(unittest.TestCase):
    def _grip_frame(self, amplitude):
        return b'\0' + encode([(amplitude, -amplitude)] * 8, MUTE, [0.0] * 8)

    def _trigger_frame(self, amplitude):
        return b'\0' + gpa6.waveform([amplitude] * 8, [0.0] * 8, [0.0] * 8, enabled=(True, True, True), selector=BOTH)

    def test_frames_at_the_cap_pass_and_above_it_do_not(self):
        self.assertTrue(frame_allowed(self._grip_frame(SAMPLE_CAP)))
        self.assertTrue(frame_allowed(self._trigger_frame(SAMPLE_CAP)))
        self.assertFalse(frame_allowed(self._grip_frame(SAMPLE_CAP * 1.2)))
        self.assertFalse(frame_allowed(self._trigger_frame(SAMPLE_CAP * 1.2)))

    def test_a_sample_clamped_to_plus_or_minus_the_cap_is_always_admitted(self):
        # Regression: with round() a full-scale negative peak was rejected whenever cap * 127.5 had a
        # fractional part below one half (0.3 -> 38.25). Check the exact clamp values for many caps.
        from trigger_route import max_offset
        for cap in (0.06, 0.10, 0.17, 0.2, 0.25, 0.3, 0.26, 0.29):
            if cap > WIRE_CEILING:
                continue
            for amplitude in (cap, -cap):
                grip = b'\0' + encode([(amplitude, amplitude)] * 8, MUTE, [0.0] * 8)
                trig = self._trigger_frame(amplitude)
                self.assertTrue(frame_allowed(grip, grip_cap=cap, trigger_cap=cap), (cap, amplitude))
                self.assertTrue(frame_allowed(trig, grip_cap=cap, trigger_cap=cap), (cap, amplitude))
            self.assertEqual(max_offset(cap), max(128 - gpa6.quantize(-cap), gpa6.quantize(cap) - 128))

    def test_one_level_beyond_the_cap_is_still_refused(self):
        from trigger_route import max_offset
        beyond = (max_offset(SAMPLE_CAP) + 1) / 127.5
        self.assertFalse(frame_allowed(self._grip_frame(beyond)))
        self.assertFalse(frame_allowed(self._trigger_frame(beyond)))

    def test_old_cap_frames_still_pass(self):
        self.assertTrue(frame_allowed(self._grip_frame(0.10)))
        self.assertTrue(frame_allowed(self._trigger_frame(0.10)))

    def test_explicit_caps_above_the_wire_ceiling_are_refused(self):
        frame = self._grip_frame(0.05)
        for bad in (WIRE_CEILING * 1.01, 0.5, 1.0, 0, -0.1, float('nan')):
            with self.assertRaises(ValueError, msg=repr(bad)):
                frame_allowed(frame, grip_cap=bad)
            with self.assertRaises(ValueError, msg=repr(bad)):
                frame_allowed(frame, trigger_cap=bad)

    def test_a_lower_explicit_cap_is_still_honoured(self):
        frame = self._grip_frame(0.2)
        self.assertTrue(frame_allowed(frame))
        self.assertFalse(frame_allowed(frame, grip_cap=0.1))


class Profiles(unittest.TestCase):
    def test_every_shipped_profile_carries_the_runtime_cap(self):
        paths = [p for pattern in ('profiles/*.json', 'profiles/user/*.json') for p in sorted(ROOT.glob(pattern))]
        self.assertTrue(paths)
        checked = 0
        for path in paths:
            data = json.loads(path.read_text())
            for key in ('sample_cap', 'trigger_sample_cap'):
                if key in data:
                    checked += 1
                    self.assertEqual(data[key], SAMPLE_CAP, '%s %s' % (path.name, key))
        self.assertGreater(checked, 0)


if __name__ == '__main__':
    unittest.main()
