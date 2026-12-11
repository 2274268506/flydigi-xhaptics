#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
from start_moonlight import pcm_gain_from_profile  # noqa: E402
from safety_limits import SAMPLE_CAP  # noqa: E402


class ProfileGain(unittest.TestCase):
    def test_missing_field_uses_default(self):
        self.assertEqual(pcm_gain_from_profile({}), 0.3)
        self.assertEqual(pcm_gain_from_profile({}, 0.6), 0.6)

    def test_valid_field_is_used(self):
        self.assertEqual(pcm_gain_from_profile({'pcm_grip_gain': 0.8}), 0.8)

    def test_invalid_field_is_refused_not_replaced(self):
        for bad in (0, -0.1, 1.5, True, float('nan'), '0.3'):
            with self.assertRaises(ValueError):
                pcm_gain_from_profile({'pcm_grip_gain': bad})



class ProfileTrigger(unittest.TestCase):
    def test_rumble_trigger_multiplier_reaches_launch_command(self):
        from start_moonlight import build_pcm_command
        profile = self._profile(pcm_trigger=True, pressure_linked=True, pcm_rumble_trigger_multiplier=2)
        cmd = build_pcm_command(profile, pcm_socket='/tmp/x/p.sock')
        self.assertEqual(cmd[cmd.index('--pcm-rumble-trigger-multiplier')+1], '2.0')
        for bad in (-1, 4.1, True, float('nan'), float('inf')):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                build_pcm_command(self._profile(pcm_rumble_trigger_multiplier=bad), pcm_socket='/tmp/x/p.sock')

    def _profile(self, **extra):
        root = os.path.join(os.path.dirname(__file__), '..')
        base = {'schema': 1, 'kind': 'experimental-audio-only-grip-profile', 'name': 't',
                'sample_cap': SAMPLE_CAP, 'native_rumble_mix': False, 'native_rumble_mode': 'off',
                'default_seconds': 30, 'preset': os.path.join(root, 'tests', 'test_pcm_profile_gain.py'),
                'auto_gain': os.path.join(root, 'tests', 'test_pcm_profile_gain.py'),
                'baseline': os.path.join(root, 'tests', 'test_pcm_profile_gain.py')}
        base.update(extra)
        return base

    def test_weak_signal_boost_is_optional_bounded_and_forwarded(self):
        from start_moonlight import build_pcm_command
        base = build_pcm_command(self._profile(), pcm_socket='/tmp/x/p.sock')
        self.assertNotIn('--pcm-grip-boost', base)
        cmd = build_pcm_command(self._profile(pcm_grip_boost=2), pcm_socket='/tmp/x/p.sock')
        self.assertEqual(cmd[cmd.index('--pcm-grip-boost') + 1], '2.0')
        for bad in (0, 4.1, True, float('nan')):
            with self.assertRaises(ValueError):
                build_pcm_command(self._profile(pcm_grip_boost=bad), pcm_socket='/tmp/x/p.sock')

    def test_trigger_is_off_by_default(self):
        from start_moonlight import build_pcm_command
        cmd = build_pcm_command(self._profile(), pcm_socket='/tmp/x/p.sock')
        self.assertNotIn('--pcm-trigger', cmd)

    def test_trigger_flags_added_when_enabled_with_pressure(self):
        from start_moonlight import build_pcm_command
        cmd = build_pcm_command(self._profile(pcm_trigger=True, pcm_trigger_gain=0.5,
                                              pressure_linked=True), pcm_socket='/tmp/x/p.sock')
        self.assertIn('--pcm-trigger', cmd)
        self.assertEqual(cmd[cmd.index('--pcm-trigger-gain') + 1], '0.5')
        self.assertIn('--pressure-linked', cmd)

    def test_trigger_refused_without_pressure_or_with_bad_gain(self):
        from start_moonlight import build_pcm_command
        with self.assertRaises(ValueError):
            build_pcm_command(self._profile(pcm_trigger=True), pcm_socket='/tmp/x/p.sock')
        with self.assertRaises(ValueError):
            build_pcm_command(self._profile(pcm_trigger=True, pressure_linked=True, pcm_trigger_gain=1.5),
                              pcm_socket='/tmp/x/p.sock')

    def test_new_mode_and_motor_keys_map_to_live_grip_flags(self):
        from start_moonlight import build_pcm_command
        cmd = build_pcm_command(self._profile(pcm_trigger=True, pressure_linked=True,
                                              pcm_trigger_motor='hold', pcm_trigger_motor_release_ms=200),
                                pcm_socket='/tmp/x/p.sock')
        self.assertEqual(cmd[cmd.index('--pcm-trigger-motor') + 1], 'hold')
        self.assertEqual(cmd[cmd.index('--pcm-trigger-motor-release-ms') + 1], '200.0')
        self.assertNotIn('--pcm-trigger-mode', cmd)

    def test_auto_mode_key_maps_to_flag(self):
        from start_moonlight import build_pcm_command
        cmd = build_pcm_command(self._profile(pcm_trigger=True, pressure_linked=True,
                                              pcm_trigger_mode='auto'), pcm_socket='/tmp/x/p.sock')
        self.assertEqual(cmd[cmd.index('--pcm-trigger-mode') + 1], 'auto')
        self.assertNotIn('--pcm-trigger-motor', cmd)

    def test_absent_keys_keep_default_command(self):
        from start_moonlight import build_pcm_command
        cmd = build_pcm_command(self._profile(pcm_trigger=True, pressure_linked=True),
                                pcm_socket='/tmp/x/p.sock')
        for flag in ('--pcm-trigger-mode', '--pcm-trigger-motor', '--pcm-trigger-motor-release-ms'):
            self.assertNotIn(flag, cmd)

    def test_invalid_mode_motor_and_exclusive_combo_are_refused(self):
        from start_moonlight import build_pcm_command
        base = dict(pcm_trigger=True, pressure_linked=True)
        for extra in ({'pcm_trigger_mode': 'bogus'}, {'pcm_trigger_motor': 'buzz'},
                      {'pcm_trigger_mode': 'auto', 'pcm_trigger_motor': 'hold'},
                      {'pcm_trigger_motor': 'hold', 'pcm_trigger_motor_pulse_ms': 1001}):
            with self.assertRaises(ValueError, msg=str(extra)):
                build_pcm_command(self._profile(**base, **extra), pcm_socket='/tmp/x/p.sock')


if __name__ == '__main__':
    unittest.main()
