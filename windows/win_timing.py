# SPDX-License-Identifier: GPL-3.0-or-later
"""Measure the output scheduler using synthetic PCM or DSP and a memory sink."""
import argparse
from statistics import mean
import time

from duty_guard import DutyGuard
from pcm_output import deliver_pcm, TICK_SECONDS
from win_dsp import HEADER
from win_pipe import PipeConsumer, TriggerPressure
from haptic_pcm_record import HEADER as PCM_HEADER
from trigger_route import TriggerRouter


def measure(seconds, baseline=False, pcm=False):
    stamps = []
    reads = 0
    seq = 0
    # Keep the normal poll, mapping and scheduling code. No pipe or HID handle.
    pipe = PipeConsumer.__new__(PipeConsumer)
    pipe._init_mapping(.3, 'hard', True)
    from win_dsp import DspFeed
    from types import SimpleNamespace
    pipe.direct = True
    pipe.pressure = TriggerPressure() if pcm else None
    pipe.dsp = None
    if pcm:
        pipe.feed.max_ready = 48
    else:
        pipe.feed = pipe.dsp = DspFeed(.3, 'movie', 'off')
    pipe.child = SimpleNamespace(pid=42)
    pipe.player = 0
    start = time.perf_counter_ns()

    def receive():
        nonlocal reads, seq
        reads += 1
        stamp = start + seq*5_000_000
        if stamp > time.perf_counter_ns():
            return None
        seq += 1
        if pcm:
            pipe.pressure.stamp = stamp
            pipe.pressure.values = (255, 128)
            return PCM_HEADER.pack(b'XHPC', 1, 0, 240, 42, seq, 1, stamp) + b'\x00\x20\x00\xe0'*240
        return HEADER.pack(b'XHDA', 1, 0, 5, 42, seq, stamp) + b'\x00\x20\x00\xe0'*5

    pipe.receive = receive
    if baseline:
        pipe.poll_until = None
    result = {}
    cpu = time.process_time()
    deliver_pcm(pipe, seconds, lambda: False, result, duty=DutyGuard(),
                trigger_enabled=pcm, pressure=pipe.pressure, trigger_mode='stereo',
                trigger_router=TriggerRouter() if pcm else None,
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
                late_ms=round(result['max_host_lateness_ms'], 3),
                underruns=pipe.feed.underruns, rejected=pipe.stats['rejected'],
                cpu_s=round(cpu, 3), reads=reads)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=int, choices=range(2, 121), default=15, metavar='2-120')
    parser.add_argument('--compare', action='store_true', help='also run original polling loop')
    parser.add_argument('--pcm', action='store_true', help='48 kHz PCM with pressure-linked triggers')
    args = parser.parse_args()
    if args.compare:
        print('baseline', measure(args.seconds, baseline=True, pcm=args.pcm), flush=True)
    print('deadline', measure(args.seconds, pcm=args.pcm), flush=True)
