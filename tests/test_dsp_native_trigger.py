# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import struct
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from live_grip import deliver, MotorQueue, live_report_allowed
from native_rumble import NativeRumbleFeed
from trigger_route import TriggerRouter
from safety_limits import SAMPLE_CAP
from start_moonlight import native_trigger_args


class NativeTransfer(unittest.TestCase):
    def run_output(self, travel, gain=.3, multiplier=1, active=True, grip_gain=.3, trigger_gain=.3):
        read_fd, write_fd = os.pipe()
        pipe = os.fdopen(read_fd, 'rb', buffering=0)
        os.set_blocking(read_fd, False)
        os.write(write_fd, struct.pack('<ff', .05, .04)*40)
        mixer = NativeRumbleFeed(mode='overlay', native_gain=grip_gain)
        mixer.pressure_updated = time.monotonic()
        if active: mixer.rumble.update(255, 255, time.monotonic())
        pressure = Mock(); pressure.poll.side_effect = travel
        router = TriggerRouter(); frames = []; result = {}
        try:
            deliver(SimpleNamespace(stdout=pipe), MotorQueue(), SimpleNamespace(lost=threading.Event()),
                    1, grip_gain, lambda: len(frames) >= len(travel), result, emit=frames.append,
                    trigger_gain=trigger_gain,
                    mixer=mixer, pressure=pressure, trigger_router=router, native_trigger_transfer=True,
                    pcm_trigger_gain=gain, pcm_rumble_trigger_multiplier=multiplier)
        finally:
            os.close(write_fd); pipe.close()
        return frames, result, router.stats()

    def test_transfer_is_per_side_and_release_restores_grips(self):
        frames, result, routes = self.run_output([(255,0), (0,255), (0,0)])
        self.assertEqual(len(frames), 3)
        for frame, muted_column in ((frames[0], 6), (frames[1], 7)):
            self.assertTrue(all(frame[muted_column+3*i] == 128 for i in range(8)))
            self.assertTrue(any(frame[5+3*i] != 128 for i in range(8)))
        self.assertTrue(any(frames[2][6+3*i] != 128 for i in range(8)))
        self.assertTrue(any(frames[2][7+3*i] != 128 for i in range(8)))
        self.assertEqual((routes['left'],routes['right'],routes['mute']), (1,1,1))
        self.assertEqual(result['native_trigger_transfer_reports'], 2)

    def test_multiplier_and_cap_match_pcm_policy(self):
        _, base, _ = self.run_output([(255,255)], gain=.1, multiplier=1)
        _, other_gain, _ = self.run_output([(255,255)], gain=.8, multiplier=1)
        self.assertEqual(base['trigger_output_peak'], other_gain['trigger_output_peak'])
        frames, doubled, _ = self.run_output([(255,255)], multiplier=2)
        self.assertAlmostEqual(doubled['trigger_output_peak'], base['trigger_output_peak']*2)
        frames, capped, _ = self.run_output([(255,255)], gain=1, multiplier=4)
        self.assertLessEqual(capped['trigger_output_peak'], SAMPLE_CAP)
        self.assertTrue(all(live_report_allowed(b'\0'+frame) for frame in frames))
        frames, zero, _ = self.run_output([(255,255)], multiplier=0)
        self.assertEqual(zero['trigger_output_peak'], 0)
        self.assertTrue(all(value == 128 for value in frames[0][5:29]))

    def test_trigger_gain_independent_of_grip_gain(self):
        _, base, _ = self.run_output([(255, 255)], grip_gain=.2, trigger_gain=.2)
        _, grip_changed, _ = self.run_output([(255, 255)], grip_gain=.8, trigger_gain=.2)
        _, trigger_changed, _ = self.run_output([(255, 255)], grip_gain=.2, trigger_gain=.4)
        self.assertAlmostEqual(base['trigger_output_peak'], grip_changed['trigger_output_peak'])
        self.assertAlmostEqual(trigger_changed['trigger_output_peak'], base['trigger_output_peak'] * 2)

    def test_without_native_rumble_audio_is_not_transferred(self):
        frames, result, routes = self.run_output([(255,0)], active=False)
        self.assertTrue(all(frames[0][5+3*i] == 128 for i in range(8)))
        self.assertTrue(any(frames[0][6+3*i] != 128 for i in range(8)))
        self.assertEqual(result.get('native_trigger_transfer_reports',0), 0)

    def test_launch_uses_existing_pcm_controls(self):
        self.assertEqual(native_trigger_args({}), [])
        args = native_trigger_args({'pcm_trigger':True,'pressure_linked':True,'pcm_trigger_gain':.5,
                                    'pcm_rumble_trigger_multiplier':2,'pcm_trigger_mode':'auto'})
        self.assertIn('--native-trigger-transfer', args)
        self.assertEqual(args[args.index('--pcm-rumble-trigger-multiplier')+1], '2.0')
        self.assertEqual(args[args.index('--pcm-trigger-mode')+1], 'auto')
        with self.assertRaises(ValueError): native_trigger_args({'pcm_trigger':True})

    def test_independent_dsp_settings_override_legacy_pcm_settings(self):
        profile = {'pressure_linked': True, 'pcm_trigger': False, 'pcm_trigger_gain': .2,
                   'pcm_rumble_trigger_multiplier': 1, 'pcm_trigger_mode': 'linear',
                   'dsp_rumble_trigger': True, 'dsp_rumble_trigger_gain': .7,
                   'dsp_rumble_trigger_multiplier': 3, 'dsp_rumble_trigger_mode': 'auto'}
        args = native_trigger_args(profile)
        self.assertNotIn('--pcm-trigger-gain', args)
        self.assertEqual(args[args.index('--pcm-rumble-trigger-multiplier') + 1], '3.0')
        self.assertEqual(args[args.index('--pcm-trigger-mode') + 1], 'auto')
        profile['dsp_rumble_trigger'] = False
        profile['pcm_trigger'] = True
        self.assertEqual(native_trigger_args(profile), [])
