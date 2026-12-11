import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from native_rumble import NativeRumbleFeed
from start_moonlight import dsp_mix_args

class MixPolicy(unittest.TestCase):
    def output(self, policy, audio, left=255, right=255, now=1):
        mixer = NativeRumbleFeed(mode='overlay', native_gain=.5, mix_policy=policy)
        mixer.rumble.update(left, right, 1)
        return mixer, mixer.mix(audio, now)

    def test_audio_priority_is_per_side_and_suppresses_transfer(self):
        mixer, output = self.output('audio_first', [(.02, 0)] * 8)
        self.assertTrue(all(left == .02 for left, right in output))
        self.assertTrue(any(right for left, right in output))
        self.assertTrue(all(left == 0 for left, right in mixer.last_carrier_pairs))
        self.assertTrue(any(right for left, right in mixer.last_carrier_pairs))

    def test_native_priority_is_per_side_and_stale_falls_back(self):
        _, output = self.output('native_first', [(.02, .03)] * 8, right=0)
        _, native = self.output('overlay', [(0, 0)] * 8, right=0)
        self.assertEqual([left for left, right in output], [left for left, right in native])
        self.assertTrue(all(right == .03 for left, right in output))
        _, stale = self.output('native_first', [(.02, .03)] * 8, now=2)
        self.assertEqual(stale, [(.02, .03)] * 8)

    def test_audio_priority_hysteresis_and_immediate_silence_release(self):
        mixer = NativeRumbleFeed(mode='overlay', mix_policy='audio_first')
        mixer.rumble.update(255, 255, 1)
        mixer.mix([(1e-8, 0)] * 8, 1)
        self.assertTrue(any(left for left, right in mixer.last_carrier_pairs))
        mixer.mix([(.001, 0)] * 8, 1.008)
        self.assertTrue(all(left == 0 for left, right in mixer.last_carrier_pairs))
        mixer.mix([(7e-5, 0)] * 8, 1.016)
        self.assertTrue(all(left == 0 for left, right in mixer.last_carrier_pairs))
        mixer.mix([(0, 0)] * 8, 1.024)
        self.assertTrue(any(left for left, right in mixer.last_carrier_pairs))
        mixer.mix([(7e-5, 0)] * 8, 1.032)
        self.assertTrue(any(left for left, right in mixer.last_carrier_pairs))

    def test_source_and_clipping_stats_are_snapshots(self):
        mixer, _ = self.output('overlay', [(.3, .3)] * 8)
        stats = mixer.stats()
        self.assertEqual([side['mixed'] for side in stats['source_blocks']], [1, 1])
        self.assertTrue(all(count > 0 for count in stats['clipped_samples']))
        mixer.mix([(0, 0)] * 8, 2)
        self.assertEqual(stats['source_blocks'][0]['silent'], 0)
        self.assertEqual(mixer.stats()['source_blocks'][0]['silent'], 1)

    def test_invalid_block_does_not_change_mixer_state(self):
        import copy
        mixer, _ = self.output('audio_first', [(.02, 0)] * 8)
        for invalid in ((float('nan'), 0), (float('inf'), 0), (True, 0), ('bad', 0), (0,)):
            before = copy.deepcopy(mixer.__dict__)
            with self.assertRaises(ValueError):
                mixer.mix([(0, 0)] * 7 + [invalid], 2)
            self.assertEqual(mixer.phase_left, before['phase_left'])
            self.assertEqual(mixer.last_carrier_pairs, before['last_carrier_pairs'])
            self.assertEqual(mixer.source_blocks, before['source_blocks'])
            self.assertEqual(mixer.audio_activity.active, before['audio_activity'].active)
            self.assertEqual(mixer.rumble.__dict__, before['rumble'].__dict__)
        with self.assertRaises(ValueError): mixer.mix([(0, 0)] * 8, float('nan'))

    def test_disconnect_clears_transient_state_but_preserves_diagnostics(self):
        mixer, _ = self.output('overlay', [(.02, 0)] * 8)
        mixer.pressure = (255, 128)
        mixer.pressure_updated = 1
        mixer.buffer = b'{partial'
        before = mixer.stats()
        mixer.disconnect()
        mixer.disconnect()  # Cleanup may run more than once.
        self.assertEqual(mixer.pressure, (0, 0))
        self.assertEqual(mixer.buffer, b'')
        self.assertEqual(mixer.last_carrier_pairs, [(0, 0)] * 8)
        self.assertEqual(mixer.last_native_pairs, [(0, 0)] * 8)
        self.assertEqual(mixer.audio_activity.active, [False, False])
        self.assertEqual(mixer.stats()['source_blocks'], before['source_blocks'])
        with self.assertRaises(OSError): mixer.pressure_sample(1.01)
        mixer.feed(b'{"left":255,"right":255}\n', 1.01)
        self.assertEqual(mixer.rumble.sample(1.01), (0, 0, False))
        self.assertEqual(mixer.mix([(0, 0)] * 8, 1.02), [(0, 0)] * 8)

    def test_native_report_counts_only_selected_nonzero_grip_contribution(self):
        mixer, _ = self.output('audio_first', [(.02, .02)] * 8)
        self.assertEqual(mixer.stats()['native_overlay_reports'], 0)
        self.assertTrue(all(pair == (0, 0) for pair in mixer.last_carrier_pairs))
        mixer.mix([(0, .02)] * 8, 1.008)
        self.assertEqual(mixer.stats()['native_overlay_reports'], 1)
        mixer.mix([(0, 0)] * 8, 2)
        self.assertEqual(mixer.stats()['native_overlay_reports'], 1)
        muted = NativeRumbleFeed(mode='overlay', native_gain=0)
        muted.rumble.update(255, 255, 1)
        muted.mix([(0, 0)] * 8, 1)
        self.assertEqual(muted.stats()['native_overlay_reports'], 0)

    def test_default_and_validation(self):
        self.assertEqual(dsp_mix_args({}), ['--dsp-mix-policy', 'overlay'])
        with self.assertRaises(ValueError): dsp_mix_args({'dsp_mix_policy':'bad'})
        with self.assertRaises(ValueError): NativeRumbleFeed(mix_policy='bad')
