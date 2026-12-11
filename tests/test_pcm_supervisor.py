#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import start_moonlight as sm  # noqa: E402
from safety_limits import SAMPLE_CAP  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def profile(**over):
    base = {
        'schema': 1, 'kind': 'experimental-audio-only-grip-profile', 'name': 'test',
        'sample_cap': SAMPLE_CAP, 'native_rumble_mix': False, 'native_rumble_mode': 'off',
        'default_seconds': 30,
        'preset': str(ROOT / 'tests' / 'test_pcm_supervisor.py'),
        'auto_gain': str(ROOT / 'tests' / 'test_pcm_supervisor.py'),
        'baseline': str(ROOT / 'tests' / 'test_pcm_supervisor.py'),
    }
    base.update(over)
    return base


class PcmCommand(unittest.TestCase):
    def test_pcm_round_has_pcm_flags_and_no_serial(self):
        cmd = sm.build_pcm_command(profile(), True, True, 30, pcm_socket='/tmp/x/pcm.sock',
                                   pcm_gain=0.3, pcm_wait=300)
        self.assertIn('--grip-source', cmd)
        self.assertEqual(cmd[cmd.index('--grip-source') + 1], 'pcm')
        self.assertEqual(cmd[cmd.index('--pcm-gain') + 1], '0.3')
        self.assertEqual(cmd[cmd.index('--pcm-socket') + 1], '/tmp/x/pcm.sock')
        self.assertNotIn('--serial', cmd)

    def test_run_round_carries_run_and_rumble_off_flags(self):
        cmd = sm.build_pcm_command(profile(), True, True, 30, pcm_socket='/tmp/x/pcm.sock')
        self.assertIn('--run', cmd)
        self.assertIn('--moonlight-rumble-off', cmd)

    def test_rumble_compatibility_switch_is_validated_and_forwarded(self):
        command=sm.build_pcm_command(profile(pcm_rumble_fallback=False), pcm_socket='/tmp/x/p')
        self.assertIn('--no-pcm-rumble-fallback',command)
        with self.assertRaises(ValueError):
            sm.build_pcm_command(profile(pcm_rumble_fallback='yes'), pcm_socket='/tmp/x/p')

    def test_dry_round_has_no_run_flag(self):
        cmd = sm.build_pcm_command(profile(), False, False, 30, pcm_socket='/tmp/x/pcm.sock')
        self.assertNotIn('--run', cmd)
        self.assertNotIn('--moonlight-rumble-off', cmd)

    def test_run_requires_rumble_off(self):
        with self.assertRaises(ValueError):
            sm.build_pcm_command(profile(), True, False, 30, pcm_socket='/tmp/x/pcm.sock')

    def test_rejects_bad_gain_duration_and_wait(self):
        for kwargs in ({'pcm_gain': 0}, {'pcm_gain': 1.5}, {'pcm_gain': True},
                       {'pcm_wait': 1}, {'pcm_wait': 301}):
            with self.assertRaises(ValueError):
                sm.build_pcm_command(profile(), False, False, 30, pcm_socket='/tmp/x/pcm.sock', **kwargs)
        with self.assertRaises(ValueError):
            sm.build_pcm_command(profile(), False, False, 31, pcm_socket='/tmp/x/pcm.sock')

    def test_rejects_native_overlay_and_wrong_cap(self):
        with self.assertRaises(ValueError):
            sm.build_pcm_command(profile(native_rumble_mode='overlay'), False, False, 30, pcm_socket='/tmp/x/p')
        with self.assertRaises(ValueError):
            sm.build_pcm_command(profile(sample_cap=0.2), False, False, 30, pcm_socket='/tmp/x/p')


if __name__ == '__main__':
    unittest.main()
