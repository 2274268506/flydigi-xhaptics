#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import os
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import moonlight_feedback as mf  # noqa: E402
import moonlight_observe as mo  # noqa: E402
from haptic_pcm_record import HEADER  # noqa: E402


class ContinuousCommand(unittest.TestCase):
    def test_continuous_adds_env_and_allows_zero_record_seconds(self):
        cmd = mo.client_command('/bin/true', '/tmp/x/feedback.sock', 0, pcm=True,
                                record_seconds=0, diagnostics=False, continuous=True)
        self.assertIn('XHAPTICS_FEEDBACK_PCM_CONTINUOUS=1', cmd)
        self.assertFalse(any(c.startswith('XHAPTICS_FEEDBACK_PCM_RECORD_SECONDS') for c in cmd))

    def test_continuous_requires_pcm_observation(self):
        with self.assertRaises(ValueError):
            mo.client_command('/bin/true', '/tmp/x/feedback.sock', 0, pcm=False,
                              record_seconds=0, continuous=True)

    def test_default_command_has_no_continuous_env(self):
        cmd = mo.client_command('/bin/true', '/tmp/x/feedback.sock', 0, pcm=True, record_seconds=10)
        self.assertFalse(any('CONTINUOUS' in c for c in cmd))


class ForwardWithoutRecorder(unittest.TestCase):
    def test_observer_forwards_valid_raw_packet_without_recorder(self):
        tmp = tempfile.TemporaryDirectory(prefix='obsfwd-')
        os.chmod(tmp.name, 0o700)
        base = Path(tmp.name)
        obs_path = base / 'obs.sock'
        fwd_path = base / 'fwd.sock'
        rx = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        rx.bind(str(fwd_path))
        rx.setblocking(False)
        result = {}

        def run():
            result['summary'] = mf.observe(str(obs_path), 2, 0, wait_seconds=1,
                                           forward_pcm_to=str(fwd_path))

        worker = threading.Thread(target=run)
        worker.start()
        deadline = time.monotonic() + 5
        while not obs_path.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        packet = HEADER.pack(b'XHPC', 1, 0, 240, os.getpid(), 1, 1, time.monotonic_ns()) + bytes(240 * 4)
        tx = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        tx.sendto(packet, str(obs_path))
        worker.join(timeout=10)
        forwarded = None
        try:
            forwarded = rx.recv(4096)
        except BlockingIOError:
            pass
        tx.close()
        rx.close()
        tmp.cleanup()
        self.assertEqual(forwarded, packet)
        self.assertEqual(result['summary']['pcm_forwarded'], 1)



class ObservationLimits(unittest.TestCase):
    def test_ordinary_observation_still_capped_at_120(self):
        with self.assertRaises(ValueError):
            mf.observe(os.path.join(tempfile.gettempdir(), 'x-never.sock'), 121, 0, wait_seconds=0)

    def test_continuous_forwarding_allows_longer_window(self):
        import inspect
        src = inspect.getsource(mf.observe)
        self.assertIn('3600 if forward_pcm_to is not None else 120', src)


if __name__ == '__main__':
    unittest.main()
