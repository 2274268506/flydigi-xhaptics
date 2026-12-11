# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline consumer: raw XHPC PCM packets -> grip pairs, with its own PCM gain.

Decodes packets with haptic_pcm_record.decode_packet (identity and freshness
checked), drops rejected packets instead of replaying them, and maps the
accepted frames with pcm_grip_map.pcm_to_grip. No device is opened and no HID
write happens here. The DSP gain is not an input.
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from haptic_pcm_record import decode_packet  # noqa: E402
from pcm_grip_map import pcm_to_grip  # noqa: E402


def consume(raw_packets, uid, pid, player, now_ns, pcm_gain):
    """Return (pairs, clipped, stats). Rejected packets are counted and skipped."""
    frames = []
    stats = {'accepted': 0, 'rejected': 0, 'frames': 0}
    for raw in raw_packets:
        try:
            meta, payload = decode_packet(raw, uid, pid, player, now_ns)
        except ValueError:
            stats['rejected'] += 1
            continue
        count = len(payload) // 4
        frames.extend(struct.unpack('<' + 'hh' * count, payload[:count * 4]))
        stats['accepted'] += 1
        stats['frames'] += count
    pairs_in = list(zip(frames[0::2], frames[1::2]))
    if not pairs_in:
        return [], 0, stats
    pairs, clipped = pcm_to_grip(pairs_in, pcm_gain)
    return pairs, clipped, stats
