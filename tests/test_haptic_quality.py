# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic samples only; no capture, virtual input, HID or output."""
import math
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from haptic_quality import shape_sample
from evaluate_haptic_quality import evaluate, metrics
from safety_limits import SAMPLE_CAP  # noqa: E402
from live_grip import MotorQueue
from start_moonlight import build_command
from trigger_route import encode, frame_allowed, MUTE, BOTH


class Quality(unittest.TestCase):
    def test_evaluator_uses_selected_shared_cap_for_shaping_and_statistics(self):
        default = evaluate()
        self.assertEqual(default['cap'], SAMPLE_CAP)
        self.assertAlmostEqual(default['knee'], SAMPLE_CAP * 2 / 3)
        self.assertIn('at_cap_ratio counts samples against the selected runtime cap', default['limits'])
        overloaded = default['cases']['overloaded_80hz_peak_2x_cap']
        self.assertEqual(overloaded['hard']['peak'], SAMPLE_CAP)
        self.assertGreater(overloaded['hard']['at_cap_ratio'], 0.5)
        self.assertEqual(overloaded['soft']['at_cap_ratio'], 0.0)

        historical = evaluate(.06)
        self.assertEqual(historical['cap'], .06)
        self.assertEqual(historical['cases']['overloaded_80hz_peak_2x_cap']['hard']['peak'], .06)

    def test_quality_metrics_and_evaluator_reject_invalid_cap(self):
        self.assertEqual(metrics([.3, 0., -.3], .3)['at_cap_ratio'], 2 / 3)
        for cap in (0, -0.1, SAMPLE_CAP * 1.1, True, float('nan')):
            with self.assertRaises(ValueError):
                evaluate(cap)

    def test_silence_and_weak_signals_are_bit_identical(self):
        for i in range(-399, 400):
            sample = i / 10000
            self.assertEqual(shape_sample(sample, mode='soft'), sample)
        self.assertEqual(shape_sample(0., mode='soft'), 0.)

    def test_soft_curve_monotonic_symmetric_bounded_and_never_boosts(self):
        for cap in (.06, .036):
            previous = 0.
            for i in range(10001):
                value = i / 10000
                output = shape_sample(value, cap, 'soft')
                self.assertGreaterEqual(output, previous)
                self.assertLessEqual(output, min(value, cap))
                self.assertEqual(shape_sample(-value, cap, 'soft'), -output)
                previous = output

    def test_knee_has_continuous_value_and_slope(self):
        knee, step = .04, 1e-8
        lo, mid, hi = [shape_sample(x, mode='soft') for x in (knee-step, knee, knee+step)]
        self.assertAlmostEqual(mid, knee)
        self.assertAlmostEqual((mid-lo)/step, 1., places=5)
        self.assertAlmostEqual((hi-mid)/step, 1., places=5)

    def test_overload_peaks_are_distinct_instead_of_flat(self):
        from safety_limits import SAMPLE_CAP
        self.assertEqual(shape_sample(9., mode='hard'), SAMPLE_CAP)  # default cap is the shared runtime cap
        values = [.06, .08, .12, .2]
        hard = [shape_sample(v, .06) for v in values]
        soft = [shape_sample(v, .06, mode='soft') for v in values]
        self.assertEqual(len(set(hard)), 1)
        self.assertEqual(len(set(soft)), len(values))
        self.assertTrue(all(0 < v < .06 for v in soft))

    def test_invalid_mode_nonfinite_and_high_cap_rejected(self):
        for value in (float('nan'), float('inf'), -float('inf')):
            with self.assertRaises(ValueError): shape_sample(value, mode='soft')
        for cap in (0., -.06, SAMPLE_CAP * 1.1, float('nan')):          # above the runtime cap is refused
            with self.assertRaises(ValueError): shape_sample(.1, cap, 'soft')
        with self.assertRaises(ValueError): shape_sample(.1, mode='boost')

    def test_queue_default_is_old_clamp_and_soft_stats_are_unambiguous(self):
        pairs = [(.01,.02),(.03,-.03),(.06,-.06),(SAMPLE_CAP * 3, -SAMPLE_CAP * 3)] * 2   # last pair overloads the cap after the .5 gain
        raw = b''.join(struct.pack('<ff', *pair) for pair in pairs)
        hard, soft = MotorQueue(), MotorQueue(peak_shaping='soft')
        for queue in (hard,soft): queue.push(raw, 1.)
        hard_output, soft_output = hard.take(1., .5), soft.take(1., .5)
        decoded = list(struct.iter_unpack('<ff',raw))
        self.assertEqual(hard_output, [(max(-SAMPLE_CAP,min(SAMPLE_CAP,l*.5)), max(-SAMPLE_CAP,min(SAMPLE_CAP,r*.5))) for l,r in decoded])
        self.assertEqual(hard.clipped, soft.clipped)
        self.assertGreater(hard.output_at_cap, 0)
        self.assertEqual(soft.output_at_cap, 0)
        self.assertGreater(soft.shaped, 0)
        self.assertEqual(hard_output[0], soft_output[0])
        self.assertEqual(soft.take(1.), [(0.,0.)]*8)

    def test_soft_frames_pass_admission_and_downstream_attenuation_not_undone(self):
        pairs = [(shape_sample(SAMPLE_CAP*1.2*math.sin(i),mode='soft'),shape_sample(-SAMPLE_CAP*2*math.sin(i),mode='soft')) for i in range(8)]
        for gain in (1.,.6,.15,0.):
            attenuated = [(l*gain,r*gain) for l,r in pairs]
            trigger = [l for l,_ in attenuated]
            self.assertTrue(frame_allowed(b'\0'+encode(attenuated,BOTH,trigger)))
            if gain == 0:
                self.assertEqual(encode(attenuated,MUTE,[0.]*8)[5:29],bytes([128])*24)

    def test_profile_default_preserved_soft_opt_in_and_bad_values_refused(self):
        profile = dict(schema=1,kind='experimental-audio-only-grip-profile',sample_cap=SAMPLE_CAP,
            native_rumble_mix=False,voice_suppression=False,gain=.3,name='fixture',default_seconds=10,
            preset=__file__,auto_gain=__file__,baseline=__file__,playback_application_name='Moonlight')
        nodes = [{'app':'Moonlight','serial':1}]
        self.assertNotIn('--peak-shaping',build_command(profile,nodes))
        command = build_command(dict(profile,peak_shaping='soft'),nodes)
        self.assertEqual(command[command.index('--peak-shaping')+1],'soft')
        self.assertNotIn('--run',command)
        for mode in (True,None,'louder'):
            with self.assertRaises(ValueError):build_command(dict(profile,peak_shaping=mode),nodes)


if __name__ == '__main__':
    unittest.main()
