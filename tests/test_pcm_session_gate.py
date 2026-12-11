#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""PCM launch gate: offline checks on synthetic paths. No process or device is touched."""
import os
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import pcm_session_gate as gate  # noqa: E402


class RequestGate(unittest.TestCase):
    def test_requires_explicit_vibration_confirmation(self):
        for request in ({'pcm_socket': '/tmp/a/forward.sock'},
                        {'pcm_socket': '/tmp/a/forward.sock', 'pcm_confirmed': False},
                        {'pcm_socket': '/tmp/a/forward.sock', 'pcm_confirmed': 'yes'}):
            with self.subTest(request=request), self.assertRaises(gate.PcmGateError):
                gate.check_pcm_request(request)

    def test_socket_must_be_absolute_and_short(self):
        with self.assertRaises(gate.PcmGateError):
            gate.check_pcm_request({'pcm_confirmed': True, 'pcm_socket': 'relative/forward.sock'})
        with self.assertRaises(gate.PcmGateError):
            gate.check_pcm_request({'pcm_confirmed': True, 'pcm_socket': '/' + 'x' * 120 + '/forward.sock'})

    def test_valid_confirmed_request_returns_path(self):
        path = gate.check_pcm_request({'pcm_confirmed': True, 'pcm_socket': '/tmp/xhaptics-fwd-x/forward.sock'})
        self.assertEqual(path, '/tmp/xhaptics-fwd-x/forward.sock')


class SocketReady(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='xhaptics-gate-')
        os.chmod(self.tmp, 0o700)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_missing_socket_is_refused(self):
        with self.assertRaises(gate.PcmGateError):
            gate.check_socket_ready(os.path.join(self.tmp, 'forward.sock'))

    def test_stale_socket_removed_but_live_socket_preserved(self):
        path = os.path.join(self.tmp, 'forward.sock')
        server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        server.bind(path)
        try:
            with self.assertRaises(gate.PcmGateError):
                gate.remove_stale_socket(path)
            self.assertTrue(os.path.exists(path))
        finally:
            server.close()
        self.assertTrue(gate.remove_stale_socket(path))
        self.assertFalse(os.path.exists(path))
        self.assertFalse(gate.remove_stale_socket(path))

    def test_stale_cleanup_refuses_regular_file(self):
        path = os.path.join(self.tmp, 'forward.sock')
        Path(path).write_text('keep')
        with self.assertRaises(gate.PcmGateError):
            gate.remove_stale_socket(path)
        self.assertEqual(Path(path).read_text(), 'keep')

    def test_regular_file_is_refused(self):
        path = os.path.join(self.tmp, 'forward.sock')
        Path(path).write_text('not a socket')
        with self.assertRaises(gate.PcmGateError):
            gate.check_socket_ready(path)

    def test_bound_socket_in_private_directory_is_accepted(self):
        path = os.path.join(self.tmp, 'forward.sock')
        server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            server.bind(path)
            self.assertTrue(gate.check_socket_ready(path))
        finally:
            server.close()

    def test_group_or_world_readable_directory_is_refused(self):
        os.chmod(self.tmp, 0o755)
        path = os.path.join(self.tmp, 'forward.sock')
        server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            server.bind(path)
            with self.assertRaises(gate.PcmGateError):
                gate.check_socket_ready(path)
        finally:
            server.close()


if __name__ == '__main__':
    unittest.main()
