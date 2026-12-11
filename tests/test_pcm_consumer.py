#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import math
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import pcm_consumer as pc  # noqa: E402
from haptic_pcm_record import HEADER  # noqa: E402
from pcm_grip_map import pcm_to_grip  # noqa: E402

PID = os.getpid()
UID = os.getuid()
NOW = 1_000_000_000


def packet(frames=240, sequence=0, stamp=NOW, amp=12000, slot=0, magic=b'XHPC', generation=1):
    payload = b''.join(struct.pack('<hh', int(amp * math.sin(i * .05)), int(amp * math.sin(i * .031)))
                       for i in range(frames))
    return HEADER.pack(magic, 1, slot, frames, PID, sequence, generation, stamp) + payload


class Consumer(unittest.TestCase):
    def test_valid_packets_map_with_pcm_gain(self):
        raws = [packet(sequence=i) for i in range(5)]
        pairs, clipped, stats = pc.consume(raws, UID, PID, 0, NOW, 0.5)
        self.assertEqual(stats, {'accepted': 5, 'rejected': 0, 'frames': 1200})
        self.assertGreater(len(pairs), 0)
        from safety_limits import SAMPLE_CAP
        self.assertLessEqual(max(max(abs(l), abs(r)) for l, r in pairs), SAMPLE_CAP + 1e-12)

    def test_bad_packets_dropped_and_counted_not_replayed(self):
        good = packet(sequence=1)
        raws = [good,
                packet(magic=b'NOPE'),              # wrong magic
                packet(stamp=NOW - 300_000_000),    # stale (> 250 ms)
                packet(slot=3),                     # wrong player slot
                good[:-4]]                          # truncated payload
        pairs, _, stats = pc.consume(raws, UID, PID, 0, NOW, 0.5)
        self.assertEqual(stats['accepted'], 1)
        self.assertEqual(stats['rejected'], 4)
        self.assertEqual(stats['frames'], 240)

    def test_no_valid_packets_gives_no_output(self):
        pairs, clipped, stats = pc.consume([packet(magic=b'NOPE')], UID, PID, 0, NOW, 0.5)
        self.assertEqual((pairs, clipped), ([], 0))
        self.assertEqual(stats['accepted'], 0)

    def test_consumer_output_equals_direct_mapping(self):
        raws = [packet(sequence=0)]
        pairs, _, _ = pc.consume(raws, UID, PID, 0, NOW, 0.4)
        frames = list(zip(*[iter(struct.unpack('<' + 'hh' * 240, raws[0][32:]))] * 2))
        direct, _ = pcm_to_grip(frames, 0.4)
        self.assertEqual(pairs, direct)


if __name__ == '__main__':
    unittest.main()
