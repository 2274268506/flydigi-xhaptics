#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import socket
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import moonlight_feedback as mf  # noqa: E402


class Forward(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.chmod(self.tmp.name, 0o700)
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_forwarded_bytes_are_identical_and_delivered(self):
        target = os.path.join(self.dir, 'pcm.sock')
        rx = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        rx.bind(target)
        tx = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        tx.setblocking(False)
        raw = b'XHPC' + bytes(range(256)) * 4
        self.assertTrue(mf.forward_pcm(tx, target, raw))
        self.assertEqual(rx.recv(4096), raw)
        rx.close(); tx.close()

    def test_absent_consumer_drops_without_raising(self):
        tx = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        tx.setblocking(False)
        failures={}
        self.assertFalse(mf.forward_pcm(tx, os.path.join(self.dir, 'missing.sock'), b'XHPC', failures))
        self.assertEqual(failures, {'consumer_unavailable':1})
        tx.close()

    def test_full_consumer_queue_drops_without_blocking(self):
        target = os.path.join(self.dir, 'full.sock')
        rx = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        rx.bind(target)
        rx.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        tx = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        tx.setblocking(False)
        failures={}
        results = [mf.forward_pcm(tx, target, b'X' * 1900, failures) for _ in range(500)]
        self.assertEqual(failures['queue_full'], results.count(False))
        self.assertIn(False, results)          # some were dropped, nothing hung
        rx.close(); tx.close()

    def test_open_forward_requires_private_directory(self):
        os.chmod(self.dir, 0o755)
        with self.assertRaises(ValueError):
            mf.open_forward(os.path.join(self.dir, 'p.sock'))
        os.chmod(self.dir, 0o700)

    def test_open_forward_accepts_absent_or_consumer_socket_only(self):
        from pathlib import Path
        fresh = os.path.join(self.dir, 'ok.sock')
        self.assertEqual(mf.open_forward(fresh), Path(fresh))          # absent: sender needs no bind
        rx = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        rx.bind(fresh)                                                   # consumer created it
        self.assertEqual(mf.open_forward(fresh), Path(fresh))
        rx.close()
        open(os.path.join(self.dir, 'regular.sock'), 'w').close()       # regular file refused
        with self.assertRaises(ValueError):
            mf.open_forward(os.path.join(self.dir, 'regular.sock'))
        os.symlink(fresh, os.path.join(self.dir, 'link.sock'))          # symlink refused
        with self.assertRaises(ValueError):
            mf.open_forward(os.path.join(self.dir, 'link.sock'))

    def test_default_off_no_forward_socket(self):
        # observe() without forward_pcm_to must not require or create any forward path.
        import inspect
        self.assertIsNone(inspect.signature(mf.observe).parameters['forward_pcm_to'].default)


if __name__ == '__main__':
    unittest.main()
