# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import math
from pathlib import Path
import sys
import unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
from safety_limits import SAMPLE_CAP  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from trigger_route import (BOTH, LEFT, MUTE, RIGHT, TriggerRouter, encode,
                           frame_allowed)
from flydigi import gpa6


def pairs(left=0.0, right=0.0):
    return [(left, right)] * 8


class RouteSelection(unittest.TestCase):
    def test_silent_block_is_mute_and_zero(self):
        router = TriggerRouter()
        route, samples, active = router.select(pairs())
        self.assertEqual(route, MUTE)
        self.assertFalse(active)
        self.assertEqual(samples, [0.0] * 8)
        self.assertEqual(router.stats()['mute'], 1)

    def test_both_uses_louder_channel(self):
        router = TriggerRouter()
        route, samples, active = router.select(pairs(0.02, 0.05), mode='both')
        self.assertEqual(route, BOTH)
        self.assertTrue(active)
        self.assertEqual(max(samples), 0.05)
        route, samples, _ = router.select(pairs(-0.05, 0.02), mode='both')
        self.assertEqual(route, BOTH)
        self.assertEqual(min(samples), -0.05)

    def test_single_sided_routes_still_reach_both_side_mode(self):
        router = TriggerRouter()
        self.assertEqual(router.select(pairs(0.0, 0.04), mode='both')[0], BOTH)
        self.assertEqual(router.select(pairs(0.04, 0.0), mode='both')[0], BOTH)
        left = TriggerRouter().select(pairs(0.04, 0.0), mode='left')
        self.assertEqual(left[0], LEFT)
        right = TriggerRouter().select(pairs(0.0, 0.04), mode='right')
        self.assertEqual(right[0], RIGHT)

    def test_auto_selects_active_or_louder_side(self):
        router = TriggerRouter()
        self.assertEqual(router.select(pairs(0.03, 0.0), mode='auto')[0], LEFT)
        self.assertEqual(router.select(pairs(0.0, 0.04), mode='auto')[0], RIGHT)
        self.assertEqual(router.select(pairs(0.03, 0.03), mode='auto')[0], BOTH)
        self.assertEqual(router.select(pairs(0.02, -0.05), mode='auto')[0], RIGHT)
        self.assertEqual(router.select(pairs(-0.06, 0.02), mode='auto')[0], LEFT)
        # auto is stateless: the same block keeps the same route.
        self.assertEqual(router.select(pairs(0.02, -0.05), mode='auto')[0], RIGHT)

    def test_stereo_identical_block_is_both(self):
        router = TriggerRouter()
        self.assertEqual(router.select(pairs(0.03, 0.03), mode='stereo')[0], BOTH)

    def test_stereo_alternates_when_channels_differ(self):
        router = TriggerRouter()
        block = [(0.03, -0.03)] * 8
        self.assertEqual(router.select(block, mode='stereo')[0], LEFT)
        self.assertEqual(router.select(block, mode='stereo')[0], RIGHT)
        self.assertEqual(router.select(block, mode='stereo')[0], LEFT)
        self.assertTrue(router.route_right_next)

    def test_stereo_single_sided_still_toggles_reference_state(self):
        router = TriggerRouter()
        self.assertEqual(router.select(pairs(0.03, 0.0), mode='stereo')[0], LEFT)
        self.assertTrue(router.route_right_next)
        self.assertEqual(router.select(pairs(0.03, -0.03), mode='stereo')[0], RIGHT)
        self.assertFalse(router.route_right_next)

    def test_cap_and_input_validation(self):
        with self.assertRaises(ValueError): TriggerRouter().select(pairs()[:7])
        with self.assertRaises(ValueError): TriggerRouter().select(pairs(), mode='nope')
        with self.assertRaises(ValueError): TriggerRouter().select(pairs(float('nan'), 0))
        with self.assertRaises(ValueError): TriggerRouter().select(pairs(), sample_cap=SAMPLE_CAP * 1.1)
        route, samples, _ = TriggerRouter().select([(2.0, -2.0)] * 8, sample_cap=SAMPLE_CAP)
        self.assertEqual(route, BOTH)
        self.assertTrue(all(abs(v) <= SAMPLE_CAP for v in samples))


class WireAdmission(unittest.TestCase):
    def test_all_routes_encode_and_pass_admission(self):
        grip = [(0.04, -0.04)] * 8
        for route in (MUTE, LEFT, RIGHT, BOTH):
            trigger = [0.0] * 8 if route == MUTE else [0.05, -0.05] * 4
            frame = encode(grip, route, trigger)
            self.assertEqual(len(frame), 32)
            self.assertTrue(frame_allowed(b'\0' + frame), route)
            control = frame[4]
            self.assertEqual(control & 0x03, route)
            self.assertEqual(bool(control & 0x04), route != MUTE)
            self.assertEqual(bool(control & 0x08) and bool(control & 0x10), True)

    def test_encoder_returns_bare_frame_for_transport_wrap(self):
        frame = encode([(0.0, 0.0)] * 8, LEFT, [0.05] * 8)
        self.assertEqual(len(frame), 32)
        wrapped = gpa6.ReportLayout(0, 32).wrap(frame)
        self.assertEqual(len(wrapped), 33)
        self.assertTrue(frame_allowed(wrapped))

    def test_control_bits_match_reference_encoder(self):
        grip = [(0.0, 0.0)] * 8
        self.assertEqual(encode(grip, MUTE, [0.0] * 8)[4], 0x9b)
        self.assertEqual(encode(grip, LEFT, [0.05] * 8)[4], 0x9c)
        self.assertEqual(encode(grip, RIGHT, [0.05] * 8)[4], 0x9d)
        self.assertEqual(encode(grip, BOTH, [0.05] * 8)[4], 0x9e)

    def test_trigger_disabled_requires_mute_and_zero_column(self):
        grip = [(0.0, 0.0)] * 8
        wrong_route = b'\0' + gpa6.waveform([0.0] * 8, [0.0] * 8, [0.0] * 8,
                                            enabled=(False, True, True), selector=LEFT)
        self.assertFalse(frame_allowed(wrong_route))
        # waveform() neutralizes disabled columns, so craft a malformed one by
        # hand: trigger enable bit clear, MUTE route, yet nonzero trigger bytes.
        payload = bytearray([0x80 | 0x08 | 0x10 | MUTE])
        for _ in range(8):
            payload += bytes([gpa6.quantize(0.05), 128, 128])
        self.assertFalse(frame_allowed(b'\0' + gpa6.frame(0x57, payload)))
        self.assertTrue(frame_allowed(b'\0' + encode(grip, MUTE, [0.0] * 8)))

    def test_trigger_enabled_rejects_mute_and_oversized_trigger(self):
        grip = [(0.0, 0.0)] * 8
        mute_with_trigger = b'\0' + gpa6.waveform([0.05] * 8, [0.0] * 8, [0.0] * 8,
                                                  enabled=(True, True, True), selector=MUTE)
        self.assertFalse(frame_allowed(mute_with_trigger))
        loud = b'\0' + gpa6.waveform([SAMPLE_CAP * 1.5] * 8, [0.0] * 8, [0.0] * 8,
                                     enabled=(True, True, True), selector=LEFT)
        self.assertFalse(frame_allowed(loud))

    def test_grip_bounds_and_structure(self):
        grip = [(SAMPLE_CAP * 1.5, 0.0)] * 8
        self.assertFalse(frame_allowed(b'\0' + encode(grip, MUTE, [0.0] * 8)))
        good = bytearray(encode([(0.0, 0.0)] * 8, LEFT, [0.05] * 8))
        good[31] ^= 1
        self.assertFalse(frame_allowed(b'\0' + bytes(good)))
        self.assertFalse(frame_allowed(b'\0' + gpa6.frame(0x53)))
        self.assertFalse(frame_allowed(b'\0' + encode([(0.0, 0.0)] * 8, LEFT, [0.05] * 8)[:-1]))


if __name__ == '__main__':
    unittest.main()
