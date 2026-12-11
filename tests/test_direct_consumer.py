#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Consumer start/stop under the lifecycle gate. Offline: stand-in processes and an injected
signaller. Nothing is spawned and no PID is ever signalled for real."""
import os
import signal
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import direct_lifecycle as dl  # noqa: E402
import direct_consumer as dc  # noqa: E402


class FakeProc:
    def __init__(self, pid, alive=True):
        self.pid = pid
        self.alive = alive

    def poll(self):
        return None if self.alive else 0


class Recorder:
    def __init__(self, pid=4242):
        self.pid = pid
        self.spawned = []
        self.signalled = []

    def spawn(self, argv):
        self.spawned.append(argv)
        return FakeProc(self.pid)

    def signal(self, pid, sig):
        self.signalled.append((pid, sig))


def ready_lifecycle():
    m = dl.DirectLifecycle()
    m.move(dl.PREPARED)
    m.move(dl.CONSUMER_READY)
    return m


class StartGate(unittest.TestCase):
    def test_refuses_without_explicit_vibration_confirmation(self):
        rec = Recorder()
        c = dc.DirectConsumer(ready_lifecycle(), rec.spawn, lambda: (True, ''), rec.signal)
        for bad in (False, None, 'yes', 1):
            with self.subTest(confirm=bad), self.assertRaises(dc.ConsumerError):
                c.start(['consumer'], confirm_vibration=bad)
        self.assertEqual(rec.spawned, [])

    def test_refuses_unless_consumer_ready(self):
        rec = Recorder()
        m = dl.DirectLifecycle()
        c = dc.DirectConsumer(m, rec.spawn, lambda: (True, ''), rec.signal)
        with self.assertRaises(dc.ConsumerError):
            c.start(['consumer'], confirm_vibration=True)
        self.assertEqual(rec.spawned, [])

    def test_fresh_preflight_failure_blocks_start(self):
        rec = Recorder()
        m = ready_lifecycle()
        c = dc.DirectConsumer(m, rec.spawn, lambda: (False, 'lease held'), rec.signal)
        with self.assertRaises(dc.ConsumerError) as ctx:
            c.start(['consumer'], confirm_vibration=True)
        self.assertIn('lease held', str(ctx.exception))
        self.assertEqual(rec.spawned, [])
        self.assertEqual(m.phase, dl.CONSUMER_READY)

    def test_confirmed_ready_start_moves_to_running_with_spawned_pid(self):
        rec = Recorder(pid=4242)
        m = ready_lifecycle()
        c = dc.DirectConsumer(m, rec.spawn, lambda: (True, ''), rec.signal)
        self.assertEqual(c.start(['consumer', '--run'], confirm_vibration=True), 4242)
        self.assertEqual(rec.spawned, [['consumer', '--run']])
        self.assertEqual(m.phase, dl.RUNNING)


class SessionGrantStart(unittest.TestCase):
    def setUp(self):
        import pcm_session_gate as psg
        self.grant = psg.SessionGrant()

    def test_session_grant_replaces_per_call_confirmation(self):
        rec = Recorder(pid=5151)
        m = ready_lifecycle()
        c = dc.DirectConsumer(m, rec.spawn, lambda: (True, ''), rec.signal)
        self.grant.grant()
        self.assertEqual(c.start(['consumer'], grant=self.grant), 5151)
        self.assertEqual(m.phase, dl.RUNNING)

    def test_revoked_grant_refuses_automatic_start(self):
        rec = Recorder()
        m = ready_lifecycle()
        c = dc.DirectConsumer(m, rec.spawn, lambda: (True, ''), rec.signal)
        self.grant.grant()
        self.grant.revoke()
        with self.assertRaises(dc.ConsumerError):
            c.start(['consumer'], grant=self.grant)
        self.assertEqual(rec.spawned, [])
        self.assertEqual(m.phase, dl.CONSUMER_READY)

    def test_no_grant_and_no_confirmation_refuses(self):
        rec = Recorder()
        c = dc.DirectConsumer(ready_lifecycle(), rec.spawn, lambda: (True, ''), rec.signal)
        with self.assertRaises(dc.ConsumerError):
            c.start(['consumer'], grant=self.grant)
        self.assertEqual(rec.spawned, [])


class StopScope(unittest.TestCase):
    def test_stop_signals_only_the_process_it_started(self):
        rec = Recorder(pid=4242)
        m = ready_lifecycle()
        c = dc.DirectConsumer(m, rec.spawn, lambda: (True, ''), rec.signal)
        c.start(['consumer'], confirm_vibration=True)
        c.stop()
        self.assertEqual(rec.signalled, [(4242, signal.SIGTERM)])
        self.assertEqual(m.phase, dl.IDLE)

    def test_stop_without_a_started_consumer_is_refused(self):
        rec = Recorder()
        c = dc.DirectConsumer(ready_lifecycle(), rec.spawn, lambda: (True, ''), rec.signal)
        with self.assertRaises(dc.ConsumerError):
            c.stop()
        self.assertEqual(rec.signalled, [])

    def test_stop_does_not_signal_an_already_exited_process(self):
        rec = Recorder(pid=4242)
        m = ready_lifecycle()
        c = dc.DirectConsumer(m, lambda argv: FakeProc(4242, alive=False), lambda: (True, ''), rec.signal)
        c.start(['consumer'], confirm_vibration=True)
        c.stop()
        self.assertEqual(rec.signalled, [])
        self.assertEqual(m.phase, dl.IDLE)


if __name__ == '__main__':
    unittest.main()
