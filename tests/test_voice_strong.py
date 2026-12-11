# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic VAD sensitivity and gate safety, not speech accuracy testing."""
import math
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from vad import VoiceDetector, speech_probability
from safety_limits import SAMPLE_CAP  # noqa: E402
from voice_gate import gate_for_profile
from evaluate_voice_gate import evaluate_chunks
from start_moonlight import build_command
from run_diagnostics import summarize


def harmonic(amplitude=.03, rate=48000):
    return [amplitude*(math.sin(2*math.pi*800*i/rate)+.6*math.sin(2*math.pi*1200*i/rate)
                      +.3*math.sin(2*math.pi*2400*i/rate))/1.9 for i in range(rate)]


class Strong(unittest.TestCase):
    def test_quiet_midband_fixture_engages_without_being_called_speech(self):
        samples=harmonic();raw=struct.pack('<%df'%len(samples),*samples)
        old=evaluate_chunks([raw],48000,'synthetic')
        new=evaluate_chunks([raw],48000,'synthetic',profile='strong')
        self.assertEqual(old['gate']['suppressed_fraction'],0.)
        self.assertGreater(new['gate']['suppressed_fraction'],.8)
        self.assertAlmostEqual(new['gate']['min_gain'],.03)
        self.assertEqual(new['detector_stats']['profile'],'strong')

    def test_score_much_less_amplitude_dependent_above_floor(self):
        quiet=speech_probability(harmonic(.02)[:1440],profile='strong')
        loud=speech_probability(harmonic(.2)[:1440],profile='strong')
        self.assertGreater(quiet,.5)
        self.assertLess(abs(quiet-loud),.05)

    def test_silence_bass_and_high_frequency_rejected_in_fixtures(self):
        for hz in (0,80,10000):
            samples=[.1*math.sin(2*math.pi*hz*i/48000) for i in range(1440)]
            self.assertLess(speech_probability(samples,profile='strong'),.25)
        self.assertEqual(speech_probability([0.]*1440,profile='strong'),0.)

    def test_pure_mid_tone_false_positive_is_exposed(self):
        samples=[.03*math.sin(2*math.pi*1500*i/48000) for i in range(1440)]
        self.assertGreater(speech_probability(samples,profile='strong'),.5)

    def test_strong_hold_eof_and_stale_release(self):
        gate=gate_for_profile('strong')
        for i in range(8):gate.apply(.9,1+i*.01)
        self.assertAlmostEqual(gate.gain_at(1.08),.03)
        for i in range(10):self.assertAlmostEqual(gate.apply(0.,1.08+i*.01),.03)
        self.assertEqual(gate.apply(0.,1.19),1.)
        gate.apply(.9,2.);gate.apply(.9,2.01)
        self.assertEqual(gate.gain_at(2.27),1.)
        gate.apply(.9,2.28);gate.apply(.9,2.29);gate.disconnect()
        self.assertEqual(gate.gain_at(2.3),1.)

    def test_strong_fragmentation_and_bad_input_recovery(self):
        values=harmonic()[:4800];raw=struct.pack('<%df'%len(values),*values)
        expected=VoiceDetector(profile='strong').feed(raw)
        detector=VoiceDetector(profile='strong');actual=[]
        for i in range(0,len(raw),137):actual+=detector.feed(raw[i:i+137])
        self.assertEqual(expected,actual)
        with self.assertRaises(ValueError):detector.feed(struct.pack('<480f',*([float('nan')]*480)))
        self.assertTrue(all(math.isfinite(p) for p in detector.feed(bytes(480*4))))

    def test_legacy_profile_stays_balanced_strong_is_explicit(self):
        profile=dict(schema=1,kind='experimental-audio-only-grip-profile',sample_cap=SAMPLE_CAP,
            native_rumble_mix=False,voice_suppression=False,gain=.3,name='fixture',default_seconds=10,
            preset=__file__,auto_gain=__file__,baseline=__file__,playback_application_name='Moonlight',voice_vad=True)
        nodes=[dict(app='Moonlight',serial=1)]
        command=build_command(profile,nodes)
        self.assertEqual(command[command.index('--voice-filter-profile')+1],'balanced')
        command=build_command(dict(profile,voice_filter_profile='strong'),nodes)
        self.assertEqual(command[command.index('--voice-filter-profile')+1],'strong')
        self.assertNotIn('--run',command)
        with self.assertRaises(ValueError):build_command(dict(profile,voice_filter_profile='unknown'),nodes)

    def test_diagnostic_exposes_updated_but_untriggered_detector(self):
        report=summarize({'voice_vad':True,'voice_gate_stats':{'updates':100,'engaged_windows':0}},'')
        self.assertTrue(any('有更新但本轮未触发' in note for note in report['notes']))

    def test_moderate_is_shallower_slower_and_releases_sooner_than_strong(self):
        moderate,strong=gate_for_profile('moderate'),gate_for_profile('strong')
        for i in range(3):
            mid=moderate.apply(.65,1+i*.01)
            deep=strong.apply(.65,1+i*.01)
            if i<2:self.assertEqual(mid,1.)
        self.assertGreater(mid,deep)
        self.assertGreaterEqual(mid,.25)
        self.assertAlmostEqual(deep,.03)
        for i in range(3):moderate.apply(0.,1.03+i*.01);strong.apply(0.,1.03+i*.01)
        self.assertEqual(moderate.apply(0.,1.06),1.)
        self.assertLess(strong.apply(0.,1.06),1.)
        self.assertEqual(strong.gain_at(1.4),1.)

    def test_moderate_score_is_strong_detector_but_distinct_gate(self):
        samples=harmonic(.02)[:1440]
        self.assertEqual(speech_probability(samples,profile='moderate'),speech_probability(samples,profile='strong'))
        gate=gate_for_profile('moderate')
        for i in range(4):self.assertEqual(gate.apply(.4,now=1+i*.01),1.)
        for i in range(4):gate.apply(.9,now=1.04+i*.01)
        self.assertEqual(gate.current_gain,.25)
        gate.disconnect();self.assertEqual(gate.gain_at(1.08),1.)


if __name__=='__main__':unittest.main()
