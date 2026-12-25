# SPDX-License-Identifier: GPL-3.0-or-later
"""Measure the real output scheduler using synthetic DSP and a memory sink."""
import argparse
from statistics import mean
import time

from duty_guard import DutyGuard
from pcm_output import deliver_pcm, TICK_SECONDS
from win_dsp import HEADER
from win_pipe import PipeConsumer


def measure(seconds, baseline=False):
    stamps = []
    reads = 0
    seq = 0
    start = time.perf_counter_ns()
    # Keep the normal poll, mapping and scheduling code. No pipe or HID handle.
    pipe = PipeConsumer.__new__(PipeConsumer)
    pipe._init_mapping(.3, 'hard', True)
    from win_dsp import DspFeed
    from types import SimpleNamespace
    pipe.feed = pipe.dsp = DspFeed(.3, 'movie', 'off')
    pipe.child = SimpleNamespace(pid=42)
    pipe.player = 0

    def receive():
        nonlocal reads, seq
        reads += 1
        stamp = start + seq*5_000_000
        if stamp > time.perf_counter_ns():
            return None
        seq += 1
        return HEADER.pack(b'XHDA', 1, 0, 5, 42, seq, stamp) + b'\x00\x20\x00\xe0'*5

    pipe.receive = receive
    if baseline:
        pipe.poll_until = None
    result = {}
    cpu = time.process_time()
    deliver_pcm(pipe, seconds, lambda: False, result, duty=DutyGuard(),
                emit=lambda frame: stamps.append(time.perf_counter_ns()), dsp_feed=pipe.dsp)
    cpu = time.process_time() - cpu
    if len(stamps) < 2 or result.get('stop_reason') != 'duration_limit':
        raise RuntimeError(result.get('stop_reason'))
    gaps = [(b-a)/1e6 for a, b in zip(stamps, stamps[1:])]
    jitter = sorted(abs(gap - TICK_SECONDS*1000) for gap in gaps)
    return dict(frames=len(stamps), mean_ms=round(mean(gaps), 4),
                p95_ms=round(jitter[int(.95*len(jitter))], 4),
                p99_ms=round(jitter[int(.99*len(jitter))], 4),
                over_1ms=sum(j > 1 for j in jitter), max_gap_ms=round(max(gaps), 4),
                cpu_s=round(cpu, 3), reads=reads)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=int, choices=range(2, 121), default=15, metavar='2-120')
    parser.add_argument('--compare', action='store_true', help='also run original polling loop')
    args = parser.parse_args()
    if args.compare:
        print('baseline', measure(args.seconds, baseline=True), flush=True)
    print('deadline', measure(args.seconds), flush=True)
