#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline checks for tools/trigger_press_stats.py on synthetic traces. No device, no evidence files."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import trigger_press_stats as ps  # noqa: E402

BINARY = [0] * 5 + [255] * 20 + [0] * 5 + [255] * 20 + [0] * 5      # two clean presses
LINEAR = [0] * 3 + [20, 60, 110, 170, 230, 255, 255, 255] + [200, 120, 40, 0] * 1 + [0] * 4


class Presses(unittest.TestCase):
    def test_binary_trace_has_no_intermediate_rise(self):
        found = ps.presses(BINARY)
        self.assertEqual(len(found), 2)
        for press in found:
            self.assertTrue(press['reached_high'])
            self.assertEqual(press['intermediate_rise_ticks'], 0)
            self.assertEqual(press['max_step'], 255)
            self.assertEqual(press['plateau_ticks_at_255'], 20)

    def test_linear_press_counts_intermediate_ticks_on_the_rise_only(self):
        found = ps.presses(LINEAR)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['intermediate_rise_ticks'], 5)      # 20,60,110,170,230
        self.assertEqual(found[0]['peak'], 255)
        self.assertEqual(found[0]['max_step'], 60)

    def test_release_values_do_not_count_as_rise(self):
        # the fall from 255 passes through intermediate values but the rise has none
        trace = [0, 0, 255, 255, 200, 100, 0, 0]
        self.assertEqual(ps.presses(trace)[0]['intermediate_rise_ticks'], 0)

    def test_values_at_or_below_rest_are_not_a_press(self):
        self.assertEqual(ps.presses([0, 3, 8, 5, 0]), [])

    def test_press_that_never_reaches_high_is_reported_but_flagged(self):
        found = ps.presses([0, 40, 60, 40, 0])
        self.assertEqual(len(found), 1)
        self.assertFalse(found[0]['reached_high'])


class Classify(unittest.TestCase):
    def test_classes(self):
        self.assertEqual(ps.classify(BINARY), 'binary')
        self.assertEqual(ps.classify(LINEAR), 'linear')
        self.assertEqual(ps.classify([0] * 50), 'idle')
        self.assertEqual(ps.classify([0, 40, 60, 40, 0]), 'idle')           # never reached high
        self.assertEqual(ps.classify(BINARY + LINEAR), 'mixed')

    def test_binary_needs_only_zero_and_full(self):
        # a stray intermediate value breaks the strict binary class even without a rise
        self.assertNotEqual(ps.classify([0, 0, 255, 255, 7, 0, 0, 255, 0]), 'binary')


class Loading(unittest.TestCase):
    def test_bad_lines_and_bad_values_are_skipped(self):
        lines = ['{"pressure": [0, 255]}', 'not json', '{"pressure": [300, 0]}', '{"pressure": [1]}',
                 '{"pressure": [true, 0]}', '{"tick": 3}', '{"pressure": [12, 13]}']
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'pcm-frames.jsonl')
            with open(path, 'w') as handle:
                handle.write('\n'.join(lines) + '\n')
            self.assertEqual(ps.load_pressure(path), [(0, 255), (12, 13)])


class Selector(unittest.TestCase):
    def test_binary_decision_time_depends_on_required_presses(self):
        one = ps.replay_selector(BINARY, binary_presses_required=1)
        two = ps.replay_selector(BINARY, binary_presses_required=2)
        three = ps.replay_selector(BINARY, binary_presses_required=3)
        self.assertEqual(one['final_mode'], 'binary')
        self.assertEqual(two['final_mode'], 'binary')
        self.assertLess(one['decided_tick'], two['decided_tick'])
        self.assertEqual(three['final_mode'], 'undecided')                # only two presses available

    def test_misclassified_linear_trigger_corrects_itself(self):
        trace = BINARY + LINEAR
        info = ps.replay_selector(trace, binary_presses_required=2)
        self.assertTrue(info['ever_binary'])
        self.assertEqual(info['final_mode'], 'linear')

    def test_linear_trace_never_enters_binary(self):
        info = ps.replay_selector(LINEAR * 4, binary_presses_required=1)
        self.assertFalse(info['ever_binary'])
        self.assertEqual(info['final_mode'], 'linear')


class Sweeps(unittest.TestCase):
    def test_required_presses_sweep_reports_both_classes(self):
        table = ps.sweep_required_presses({'a': BINARY, 'b': LINEAR * 3, 'c': [0] * 30})
        self.assertEqual(table[1]['binary_total'], 1)
        self.assertEqual(table[1]['linear_total'], 1)                      # idle trace is skipped
        self.assertEqual(table[1]['binary_decided'], 1)
        self.assertEqual(table[3]['binary_decided'], 0)
        self.assertEqual(table[1]['linear_ever_binary'], 0)

    def test_gate_onset_delay_grows_with_debounce(self):
        zero = ps.gate_response(BINARY, debounce_ms=0.0)
        tick = ps.gate_response(BINARY, debounce_ms=8.0)
        ten = ps.gate_response(BINARY, debounce_ms=10.0)
        self.assertEqual(zero['onset_delay_ticks_max'], 0)
        self.assertEqual(tick['onset_delay_ticks_max'], 1)
        self.assertEqual(ten['onset_delay_ticks_max'], 2)                  # 10 ms needs a second 8 ms tick
        self.assertEqual(ten['accepted_presses'], ten['raw_presses'])

    def test_pulse_shorter_than_debounce_is_rejected(self):
        blip = [0] * 5 + [255] * 1 + [0] * 5
        result = ps.gate_response(blip, debounce_ms=16.0)
        self.assertEqual(result['raw_presses'], 1)
        self.assertEqual(result['accepted_presses'], 0)

    def test_threshold_is_irrelevant_for_a_strict_binary_trace(self):
        counts = {t: ps.gate_response(BINARY, press_threshold=t, debounce_ms=0.0)['accepted_presses']
                  for t in (1, 64, 128, 254)}
        self.assertEqual(set(counts.values()), {2})

    def test_sweep_gate_only_uses_binary_traces(self):
        rows = ps.sweep_gate({'a': BINARY, 'b': LINEAR}, thresholds=(128,), debounces=(0.0,))
        self.assertEqual(rows[0]['raw_presses'], 2)


class Plateaus(unittest.TestCase):
    def test_run_lengths(self):
        self.assertEqual(ps.plateaus([0, 0, 255, 255, 255, 0]), [(0, 2), (255, 3), (0, 1)])
        self.assertEqual(ps.plateaus([]), [])


class CommandLine(unittest.TestCase):
    def _write_trace(self, tmp, pairs):
        run = os.path.join(tmp, 'live-grip-20260101T000000.000000Z')
        os.mkdir(run)
        path = os.path.join(run, 'pcm-frames.jsonl')
        with open(path, 'w') as handle:
            for tick, pair in enumerate(pairs):
                handle.write(json.dumps({'tick': tick, 'pressure': list(pair)}) + '\n')
        return path

    def test_out_file_is_new_only_and_input_is_not_modified(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_trace(tmp, [(v, 0) for v in BINARY])
            with open(path, 'rb') as handle:
                before = handle.read()
            out = os.path.join(tmp, 'report.json')
            self.assertEqual(ps.main([path, '--out', out]), 0)
            with open(out) as handle:
                report = json.load(handle)
            self.assertIn('required_presses_sweep', report)
            self.assertEqual(report['per_trace'][path]['left']['classification'], 'binary')
            with open(path, 'rb') as handle:
                self.assertEqual(handle.read(), before)
            with self.assertRaises(FileExistsError):
                ps.main([path, '--out', out])


if __name__ == '__main__':
    unittest.main()
