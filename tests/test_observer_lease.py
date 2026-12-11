#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import moonlight_feedback as mf  # noqa: E402
from output_owner import output_lease, OutputBusy  # noqa: E402


class ObserverLeasePolicy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.chmod(self.tmp.name, 0o700)
        self.lease = os.path.join(self.tmp.name, 'out.lock')

    def tearDown(self):
        self.tmp.cleanup()

    def test_observer_runs_while_run_lease_is_held(self):
        # A waiting --run consumer holds the lease; the observer must still start.
        with output_lease(True, path=self.lease):
            result = mf.observe(os.path.join(self.tmp.name, 'obs.sock'), 1, 0, wait_seconds=1)
        self.assertEqual(result['event'], 'observer_summary')
        self.assertFalse(result['observation_started'])   # no feedback arrived; window closed by timeout

    def test_two_run_leases_still_exclude_each_other(self):
        with output_lease(True, path=self.lease):
            with self.assertRaises(OutputBusy):
                with output_lease(True, path=self.lease):
                    pass

    def test_observer_modules_do_not_take_output_lease(self):
        for name in ('moonlight_feedback.py', 'moonlight_observe.py'):
            src = open(os.path.join(os.path.dirname(__file__), '..', 'tools', name), encoding='utf-8').read()
            self.assertNotIn('output_lease(True', src, name)


if __name__ == '__main__':
    unittest.main()
