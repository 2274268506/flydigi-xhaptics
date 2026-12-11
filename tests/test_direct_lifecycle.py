#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Direct-mode lifecycle state machine. Offline and pure: no process, socket or device."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import direct_lifecycle as dl  # noqa: E402


class HappyPath(unittest.TestCase):
    def test_full_order_prepare_consumer_run_stop_idle(self):
        m = dl.DirectLifecycle()
        for target in (dl.PREPARED, dl.CONSUMER_READY, dl.RUNNING, dl.STOPPING, dl.IDLE):
            m.move(target)
        self.assertEqual(m.phase, dl.IDLE)
        self.assertEqual(len(m.history), 5)

    def test_running_cannot_be_entered_without_consumer_ready(self):
        m = dl.DirectLifecycle()
        m.move(dl.PREPARED)
        with self.assertRaises(dl.LifecycleError):
            m.move(dl.RUNNING)
        self.assertEqual(m.phase, dl.PREPARED)


class Refusals(unittest.TestCase):
    def test_idle_cannot_skip_to_running_or_consumer_ready(self):
        m = dl.DirectLifecycle()
        for target in (dl.RUNNING, dl.CONSUMER_READY, dl.STOPPING):
            with self.subTest(target=target), self.assertRaises(dl.LifecycleError):
                m.move(target)
        self.assertEqual(m.phase, dl.IDLE)

    def test_refused_transition_leaves_state_and_history_unchanged(self):
        m = dl.DirectLifecycle()
        m.move(dl.PREPARED, 'prepared')
        before = list(m.history)
        with self.assertRaises(dl.LifecycleError):
            m.move(dl.IDLE + 'x')
        self.assertEqual(m.history, before)


class Guards(unittest.TestCase):
    def test_guard_failure_blocks_transition_and_keeps_state(self):
        m = dl.DirectLifecycle(guards={dl.PREPARED: lambda: (False, 'no socket path')})
        with self.assertRaises(dl.LifecycleError) as ctx:
            m.move(dl.PREPARED)
        self.assertIn('no socket path', str(ctx.exception))
        self.assertEqual(m.phase, dl.IDLE)
        self.assertEqual(m.history, [])

    def test_passing_guard_allows_transition(self):
        m = dl.DirectLifecycle(guards={dl.PREPARED: lambda: (True, '')})
        m.move(dl.PREPARED)
        self.assertEqual(m.phase, dl.PREPARED)

    def test_guard_on_later_phase_does_not_affect_earlier_transition(self):
        m = dl.DirectLifecycle(guards={dl.CONSUMER_READY: lambda: (False, 'lease held')})
        m.move(dl.PREPARED)
        with self.assertRaises(dl.LifecycleError):
            m.move(dl.CONSUMER_READY)
        self.assertEqual(m.phase, dl.PREPARED)


class Recovery(unittest.TestCase):
    def test_error_returns_to_idle_only(self):
        m = dl.DirectLifecycle()
        m.move(dl.PREPARED)
        m.move(dl.ERROR, 'consumer failed')
        for target in (dl.RUNNING, dl.CONSUMER_READY, dl.PREPARED):
            with self.subTest(target=target), self.assertRaises(dl.LifecycleError):
                m.move(target)
        m.move(dl.IDLE)
        self.assertEqual(m.phase, dl.IDLE)

    def test_running_cannot_drop_straight_to_idle(self):
        m = dl.DirectLifecycle()
        for target in (dl.PREPARED, dl.CONSUMER_READY, dl.RUNNING):
            m.move(target)
        with self.assertRaises(dl.LifecycleError):
            m.move(dl.IDLE)
        self.assertEqual(m.phase, dl.RUNNING)
        m.move(dl.ERROR)
        self.assertTrue(m.can(dl.IDLE))

    def test_status_reports_phase_and_recent_history(self):
        m = dl.DirectLifecycle()
        m.move(dl.PREPARED, 'reserve path')
        status = m.status()
        self.assertEqual(status['phase'], dl.PREPARED)
        self.assertEqual(status['history'], [(dl.IDLE, dl.PREPARED, 'reserve path')])


if __name__ == '__main__':
    unittest.main()
