# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline tests for the opt-in HID writer thread; no device access."""
import threading
import time
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from hid_writer import HidWriter


class HidWriterTests(unittest.TestCase):
    def test_validation(self):
        with self.assertRaises(TypeError):
            HidWriter('not callable')
        for capacity in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                HidWriter(lambda frame: None, capacity=capacity)

    def test_writes_all_fast_frames(self):
        seen = []
        writer = HidWriter(seen.append, capacity=8)
        try:
            for i in range(5):
                self.assertTrue(writer.submit(bytes([i])))
            for _ in range(200):
                if writer.written == 5:
                    break
                time.sleep(0.005)
            self.assertEqual(seen, [bytes([i]) for i in range(5)])
            stats = writer.stats()
            self.assertEqual(stats['written'], 5)
            self.assertEqual(stats['dropped'], 0)
        finally:
            self.assertTrue(writer.close())

    def test_bounded_queue_drops_instead_of_blocking(self):
        release = threading.Event()
        entered = threading.Event()

        def slow(frame):
            entered.set()
            release.wait(2)

        writer = HidWriter(slow, capacity=1)
        try:
            writer.submit(b'a')          # in flight
            self.assertTrue(entered.wait(1))
            writer.submit(b'b')          # fills the one queue slot
            self.assertFalse(writer.submit(b'c'))  # full -> dropped
            self.assertEqual(writer.stats()['dropped'], 1)
        finally:
            release.set()
            self.assertTrue(writer.close())

    def test_transport_error_is_surfaced_and_stops_accepting(self):
        def boom(frame):
            raise OSError('fixture write failure')

        writer = HidWriter(boom, capacity=2)
        try:
            writer.submit(b'a')
            for _ in range(200):
                if writer.error is not None:
                    break
                time.sleep(0.005)
            self.assertIn('fixture write failure', writer.error)
            self.assertFalse(writer.submit(b'b'))
        finally:
            writer.close()

    def test_close_discards_pending_before_cleanup(self):
        release = threading.Event()
        entered = threading.Event()
        written = []

        def blocked(frame):
            if not entered.is_set():
                entered.set()
                release.wait(2)
            written.append(frame)

        writer = HidWriter(blocked, capacity=8)
        writer.submit(b'inflight')
        self.assertTrue(entered.wait(1))
        writer.submit(b'stale-1')
        writer.submit(b'stale-2')
        release.set()
        self.assertTrue(writer.close())
        self.assertEqual(written, [b'inflight'])       # pending stale frames discarded
        self.assertEqual(writer.stats()['discarded_on_close'], 2)
        # The caller may now send cleanup frames itself; the writer takes no more.
        self.assertFalse(writer.submit(b'after-close'))


if __name__ == '__main__':
    unittest.main()
