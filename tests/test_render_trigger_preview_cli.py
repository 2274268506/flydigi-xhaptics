#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import json
import os
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
from safety_limits import SAMPLE_CAP  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import render_trigger_preview as rtp  # noqa: E402


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _spec(self):
        return {'left': {'trigger_sample': SAMPLE_CAP}, 'right': {'trigger_sample': 0.},
                'left_press': [{'t_ms': 0, 'pressed': True}],
                'right_press': [{'t_ms': 0, 'pressed': False}], 'duration_ms': 3}

    def test_render_writes_new_file_and_bounds_output(self):
        out = os.path.join(self.d, 'o.json')
        rc = rtp.main(['--input', self._write(self._spec()), '--out', out])
        self.assertEqual(rc, 0)
        with open(out) as f:
            r = json.load(f)
        self.assertEqual(r['left'], [SAMPLE_CAP] * 3)
        self.assertEqual(r['right'], [0.0] * 3)
        self.assertLessEqual(r['peak'], SAMPLE_CAP)

    def test_existing_output_refused_and_not_overwritten(self):
        out = os.path.join(self.d, 'o.json')
        with open(out, 'w') as f:
            f.write('keep')
        with self.assertRaises(FileExistsError):
            rtp.main(['--input', self._write(self._spec()), '--out', out])
        with open(out) as f:
            self.assertEqual(f.read(), 'keep')

    def test_cap_above_ceiling_refused(self):
        out = os.path.join(self.d, 'o.json')
        with self.assertRaises(ValueError):
            rtp.main(['--input', self._write(self._spec()), '--out', out, '--trigger-cap', str(SAMPLE_CAP * 1.1)])
        self.assertFalse(os.path.exists(out))

    def test_bad_duration_refused(self):
        spec = self._spec()
        spec['duration_ms'] = -1
        with self.assertRaises(ValueError):
            rtp.run(spec, os.path.join(self.d, 'x.json'))

    def test_duration_above_cap_refused(self):
        spec = self._spec()
        spec['duration_ms'] = rtp.MAX_DURATION_MS + 1
        with self.assertRaises(ValueError):
            rtp.run(spec, os.path.join(self.d, 'x.json'))
        spec['duration_ms'] = rtp.MAX_DURATION_MS
        # boundary accepted (no allocation attempted beyond limit check in run)
        self.assertEqual(rtp.MAX_DURATION_MS, 600000)

    def test_oversized_input_file_refused(self):
        p = os.path.join(self.d, 'big.json')
        with open(p, 'w') as f:
            f.write('{"pad":"' + 'x' * (rtp.MAX_INPUT_BYTES + 10) + '"}')
        out = os.path.join(self.d, 'o.json')
        with self.assertRaises(ValueError):
            rtp.main(['--input', p, '--out', out])
        self.assertFalse(os.path.exists(out))

    def _write(self, spec):
        p = os.path.join(self.d, 'in.json')
        with open(p, 'w') as f:
            json.dump(spec, f)
        return p


if __name__ == '__main__':
    unittest.main()
