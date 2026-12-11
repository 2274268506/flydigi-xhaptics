#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Preflight guards wired into the lifecycle. Offline: a socket bound in this process,
a fake lock path and fake sysfs candidates. No consumer, lease or HID node is touched."""
import os
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import direct_lifecycle as dl  # noqa: E402
import direct_preflight as pf  # noqa: E402


class Integration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='xhaptics-pf-')
        os.chmod(self.tmp, 0o700)
        self.sock_path = os.path.join(self.tmp, 'forward.sock')
        self.lock = os.path.join(self.tmp, 'output.lock')
        Path(self.lock).write_text('')
        os.chmod(self.lock, 0o600)
        self.server = None

    def tearDown(self):
        if self.server is not None:
            self.server.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def bind_consumer(self):
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.server.bind(self.sock_path)

    def lifecycle(self, socket_path, candidates):
        return dl.DirectLifecycle(guards=pf.guards(socket_path, self.lock, candidates))

    def test_prepared_requires_a_forward_path(self):
        m = self.lifecycle(None, ['/dev/hidraw7'])
        with self.assertRaises(dl.LifecycleError):
            m.move(dl.PREPARED)
        self.assertEqual(m.phase, dl.IDLE)

    def test_consumer_ready_refused_until_socket_is_bound(self):
        m = self.lifecycle(self.sock_path, ['/dev/hidraw7'])
        m.move(dl.PREPARED)
        with self.assertRaises(dl.LifecycleError):
            m.move(dl.CONSUMER_READY)
        self.assertEqual(m.phase, dl.PREPARED)

    def test_consumer_ready_refused_when_controller_not_visible(self):
        self.bind_consumer()
        m = self.lifecycle(self.sock_path, [])
        m.move(dl.PREPARED)
        with self.assertRaises(dl.LifecycleError) as ctx:
            m.move(dl.CONSUMER_READY)
        self.assertIn('controller', str(ctx.exception))
        self.assertEqual(m.phase, dl.PREPARED)

    def test_consumer_ready_allowed_when_socket_bound_lease_free_and_controller_visible(self):
        self.bind_consumer()
        m = self.lifecycle(self.sock_path, ['/dev/hidraw7'])
        m.move(dl.PREPARED)
        m.move(dl.CONSUMER_READY)
        self.assertEqual(m.phase, dl.CONSUMER_READY)


if __name__ == '__main__':
    unittest.main()
