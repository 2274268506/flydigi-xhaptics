# SPDX-License-Identifier: GPL-3.0-or-later
"""Run one simulated hour with a 200 ms audio outage each minute. No hardware."""
import struct
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root/'windows'), str(root/'tools')]
from win_dsp import DspFeed, HEADER


def main():
    clock = SimpleNamespace(perf_counter_ns=lambda: now, perf_counter=lambda: now/1e9)
    feed = DspFeed(.6, 'movie', 'overlay')
    peak = 0
    payload = struct.pack('<hh', 22000, -12000)*8
    with patch('win_dsp.time', clock):
        for tick in range(450_000):
            now = 1_000_000_000 + tick*8_000_000
            if tick % 7500 < 7475:
                packet = HEADER.pack(b'XHDA', 1, 0, 8, 42, tick, now) + payload
                accepted = feed.push(packet, 42, 0, now)
                assert accepted
            feed.update(now, None)
            assert len(feed.ready) == len(feed.stamps) <= 48
            block = feed.take(8)
            level = max(abs(x) for pair in block for x in pair)
            peak = max(peak, level)
            if tick % 7500 == 7499:
                assert level == 0
            if tick % 7500 == 0:
                assert level > 0
    assert peak <= .30 and feed.interruptions == 60 and feed.dropped == 0
    assert feed.underruns == 720 and feed.taken == 3_600_000
    print(feed.mapping_stats(), peak, feed.taken)


if __name__ == '__main__':
    main()
