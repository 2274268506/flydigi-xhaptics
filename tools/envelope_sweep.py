#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline sweep of the grip envelope head gain over a recorded PCM file.

Reads an s16le stereo recording (48 kHz), maps it through pcm_to_grip with a
fixed PCM gain, then reports level statistics for each head_db value. Writes
nothing to devices and changes no defaults.
"""
import argparse
import array
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcm_grip_map as pg  # noqa: E402
from grip_envelope import GripEnvelopeShaper  # noqa: E402
from safety_limits import SAMPLE_CAP  # noqa: E402

MAX_FRAMES = 48000 * 60  # one minute at most, keeps the report bounded


def load_frames(path, seconds):
    raw = open(path, 'rb').read()
    count = min(len(raw) // 4, int(seconds * 48000) if seconds else MAX_FRAMES)
    samples = array.array('h')
    samples.frombytes(raw[:count * 4])
    return list(zip(samples[0::2], samples[1::2]))


def stats(pairs):
    values = [max(abs(l), abs(r)) for l, r in pairs]
    n = len(values)
    return {'mean': round(sum(values) / n, 5), 'frac_ge_0_02': round(sum(1 for v in values if v >= 0.02) / n, 4),
            'peak': round(max(values), 5)}


def sweep(recording, pcm_gain, head_db_values, seconds=None):
    frames = load_frames(recording, seconds)
    base, _ = pg.pcm_to_grip(frames, pcm_gain)
    rows = [{'head_db': 0.0, 'heads': 0, **stats(base)}]
    for db in head_db_values:
        shaper = GripEnvelopeShaper(head_db=db, head_ms=30.0, lockout_ms=70.0, release_ms=150.0)
        shaped = []
        for i in range(0, len(base), 8):
            shaped += shaper.process(base[i:i + 8])
        if max(max(abs(l), abs(r)) for l, r in shaped) > SAMPLE_CAP + 1e-12:
            raise ValueError('shaped output exceeded the cap')
        rows.append({'head_db': db, 'heads': shaper.heads, **stats(shaped)})
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description='Offline head-gain sweep over a recorded PCM file.')
    ap.add_argument('--recording', required=True)
    ap.add_argument('--pcm-gain', type=float, default=0.3)
    ap.add_argument('--head-db', type=float, nargs='+', default=[3.0, 6.0, 9.0, 12.0])
    ap.add_argument('--seconds', type=float, default=None)
    args = ap.parse_args(argv)
    print(json.dumps(sweep(args.recording, args.pcm_gain, args.head_db, args.seconds), indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
