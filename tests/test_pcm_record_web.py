#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Web PCM recording controller: validation and state only. Offline; never starts the observer."""
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import pcm_record_web as prw  # noqa: E402


class FakeRuntime:
    def __init__(self, active=False):
        self.active = active

    def status(self):
        return {'active': self.active}


class Validation(unittest.TestCase):
    def test_stable_endpoint_rebind_receives_from_same_sender(self):
        from pcm_live_consumer import PcmLiveConsumer
        from haptic_pcm_record import HEADER
        import time
        directory = Path(self.tmp.name) / 'stable'; directory.mkdir(mode=0o700)
        endpoint = directory / 'forward.sock'
        sender = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            for sequence in (1, 2):
                consumer = PcmLiveConsumer(endpoint, 0, .2, direct=True)
                try:
                    packet = HEADER.pack(b'XHPC', 1, 0, 1, os.getpid(), sequence, 1, time.monotonic_ns()) + b'\x01\x00\x00\x00'
                    sender.sendto(packet, str(endpoint))
                    consumer.poll(timeout=1)
                    self.assertEqual(consumer.stats['accepted'], 1)
                    self.assertEqual(consumer.stats['rejected'], 0)
                finally:
                    consumer.close()
                self.assertFalse(endpoint.exists())
        finally:
            sender.close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.controller = prw.PcmRecordController(Path(self.tmp.name), FakeRuntime())

    def tearDown(self):
        self.controller.close()
        self.tmp.cleanup()

    def test_seconds_must_be_an_integer_within_one_to_sixty(self):
        for bad in (0, 61, 1.5, True, '5', None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.controller.prepare({'seconds': bad})
        self.assertFalse(self.controller.status()['active'])

    def test_refused_while_output_is_running(self):
        controller = prw.PcmRecordController(Path(self.tmp.name), FakeRuntime(active=True))
        with self.assertRaises(ValueError):
            controller.prepare({'seconds': 5})

    def test_non_object_request_is_refused(self):
        with self.assertRaises(ValueError):
            self.controller.prepare(['seconds', 5])

    def test_forward_directory_is_private_and_short_and_cleaned_up(self):
        controller = prw.PcmRecordController(Path(self.tmp.name), FakeRuntime())
        controller.forward_dir = Path(tempfile.mkdtemp(prefix='xhaptics-fwd-'))
        os.chmod(controller.forward_dir, 0o700)
        controller.forward_socket = controller.forward_dir / 'forward.sock'
        self.assertEqual(oct(controller.forward_dir.stat().st_mode & 0o777), '0o700')
        self.assertLess(len(os.fsencode(controller.forward_socket)), 108)
        controller._cleanup_forward()
        self.assertIsNone(controller.forward_dir)
        self.assertIsNone(controller.forward_socket)
        self.assertFalse(Path(controller.forward_socket or '/nonexistent').exists())

    def test_forward_directory_survives_observer_exit_until_replaced_or_closed(self):
        controller = prw.PcmRecordController(Path(self.tmp.name), FakeRuntime())
        controller.forward_dir = Path(tempfile.mkdtemp(prefix='xhaptics-fwd-'))
        controller.forward_socket = controller.forward_dir / 'forward.sock'

        class Finished:
            def poll(self):
                return 0

        controller.child = Finished()
        controller.directory = Path(self.tmp.name)
        controller.status()
        self.assertTrue(controller.forward_dir.exists(), 'consumer may still need the socket path')
        controller.close()
        self.assertFalse(Path(controller.forward_socket or '/nonexistent').exists())
        self.assertIsNone(controller.forward_dir)

    def test_consumer_command_is_text_only_and_absent_when_idle(self):
        controller = prw.PcmRecordController(Path(self.tmp.name), FakeRuntime())
        self.assertEqual(controller.status()['consumer_command'], '')

    def test_continuous_mode_builds_unbounded_pcm_forward_command(self):
        controller = prw.PcmRecordController(Path(self.tmp.name), FakeRuntime())
        controller.root = Path(__file__).resolve().parents[1]
        from unittest.mock import patch
        with patch.object(controller, '_stable_forward_dir', return_value=Path(self.tmp.name) / 'stable'), patch('pcm_record_web.subprocess.Popen') as spawn:
            status = controller.prepare({'mode': 'continuous', 'seconds': 30})
            first = status['forward_socket']
            controller.stop()
            self.assertEqual(controller.prepare({'mode': 'continuous', 'seconds': 30})['forward_socket'], first)
            controller.close()
        spawn.assert_not_called()
        self.assertTrue(status['active'])
        self.assertTrue(status['forward_socket'])
        self.assertIn('PCM_CONTINUOUS=1', status['command'])

    def test_idle_status_has_no_command_and_stop_is_harmless(self):
        status = self.controller.status()
        self.assertFalse(status['active'])
        self.assertEqual(status['command'], '')
        self.assertFalse(self.controller.stop()['active'])


if __name__ == '__main__':
    unittest.main()
