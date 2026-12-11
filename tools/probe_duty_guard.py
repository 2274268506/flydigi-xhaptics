#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline duty-guard probe: reproduce the constant-vs-alternating defect cases.

The fixed governor compares a peak-hold envelope against the cap-relative
threshold, so a full-scale alternating waveform trips while constant DC and
genuine gaps reset the sustained timer. This writes a JSON summary of each
synthetic case (constant, sine at several frequencies/amplitudes, intermittent
bursts) so the behavior stays reproducible without hardware.
"""
import argparse
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from duty_guard import DutyGuard


def _sine(seconds, sample_rate, frequency, peak):
    return [(i / sample_rate, peak * math.sin(2 * math.pi * frequency * (i / sample_rate)))
            for i in range(round(seconds * sample_rate))]


def _constant(seconds, sample_rate, value):
    return [(i / sample_rate, value) for i in range(round(seconds * sample_rate))]


def _intermittent(seconds, sample_rate, on, off, value):
    samples = []
    period = on + off
    for i in range(round(seconds * sample_rate)):
        now = i / sample_rate
        phase = now % period
        samples.append((now, value if phase < on else 0.0))
    return samples


def _run(name, samples, cap=0.06):
    guard = DutyGuard(sample_cap=cap, window_seconds=10, cooldown_seconds=5, release_seconds=0.5)
    tripped_at = None
    for now, value in samples:
        guard.apply(value, value, now)
        if guard.limited_reports > 0 and tripped_at is None:
            tripped_at = now
    return {'case': name, 'sample_cap': cap,
            'seconds': round(samples[-1][0], 3) if samples else 0,
            'tripped_at_seconds': round(tripped_at, 4) if tripped_at is not None else None,
            'stats': guard.stats()}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--out', type=Path, help='Write JSON here; default stdout')
    args = parser.parse_args()
    cases = [
        _run('constant_0.06', _constant(12, 1000, 0.06)),
        _run('sine_80Hz_peak_0.06', _sine(12, 1000, 80, 0.06)),
        _run('sine_80Hz_peak_0.03', _sine(12, 1000, 80, 0.03)),
        _run('sine_20Hz_peak_0.06', _sine(12, 1000, 20, 0.06)),
        _run('sine_20Hz_peak_0.03', _sine(12, 1000, 20, 0.03)),
        _run('intermittent_1s_on_2s_off_0.06', _intermittent(12, 1000, 1.0, 2.0, 0.06)),
    ]
    result = {
        'classification': 'offline synthetic probe of the fixed duty guard; no audio capture or motor output',
        'root_cause': 'old per-sample threshold reset the sustained timer on every zero crossing, so a full-scale alternating waveform never tripped while constant DC did',
        'fix': 'peak-hold envelope (instant attack, exponential release 0.5 s) compared against the same cap-relative threshold; sustained full-amplitude waveform of any frequency trips, genuine drops release and reset',
        'tool': 'tools/duty_guard.py',
        'cases': cases,
    }
    text = json.dumps(result, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + '\n')
        print(args.out)
    else:
        print(text)


if __name__ == '__main__':
    main()
