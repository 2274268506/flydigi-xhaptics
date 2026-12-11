# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from live_supervisor import classify_cycle,cycle_decision


class ClassifyCycle(unittest.TestCase):
    def test_device_loss_is_retried(self):
        self.assertEqual(classify_cycle({'cleanup_unavailable_device_lost': 'No such device'}), 'retry_device')
        self.assertEqual(classify_cycle({'error': 'No such device'}), 'retry_device')
        self.assertEqual(classify_cycle({'error': 'hidraw disconnected'}), 'retry_device')

    def test_identity_or_config_change_stops(self):
        for error in ('UUID changed before session open', 'firmware mismatch',
                      'RAM differs from baseline', 'identity mismatch',
                      'active profile changed'):
            self.assertEqual(classify_cycle({'error': error}), 'stop', error)

    def test_missing_or_unclassified_result_stops(self):
        self.assertEqual(classify_cycle(None), 'stop')
        self.assertEqual(classify_cycle({}), 'stop')
        self.assertEqual(classify_cycle({'error': 'unexpected failure'}), 'stop')

    def test_identity_mismatch_not_retried_despite_cleanup_loss(self):
        self.assertEqual(classify_cycle({'error':'RAM differs','cleanup_unavailable_device_lost':'removed'}),'stop')

    def test_interrupt_or_unverified_success_never_restarts_output(self):
        good={'cleanup_errors':[],'ram_unchanged':True,'stop_reason':'duration_limit'}
        self.assertEqual(cycle_decision(0,None,False,True),'stop')
        self.assertEqual(cycle_decision(130,good,False,True),'stop')
        self.assertEqual(cycle_decision(0,dict(good,ram_unchanged=None),False,True),'stop')
        self.assertEqual(cycle_decision(0,good,True,True),'signal')
        self.assertEqual(cycle_decision(0,dict(good,stop_reason='signal'),False,True),'signal')
        self.assertEqual(cycle_decision(0,dict(good,stop_reason='audio_stalled'),False,True),'stop')
        self.assertEqual(cycle_decision(0,dict(good,stop_reason='pressure_input_lost'),False,True),'retry_device')


if __name__ == '__main__':
    unittest.main()
