#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline comparison of every extracted grip/trigger preset.

Renders one synthetic mixed fixture through each preset and records output
peaks, mean absolute value, RMS and nonzero density. Auto-gain is a live
stream-mode stage, so it is intentionally not part of this offline matrix.
Never opens HID.
"""
import argparse
import datetime
import json
import math
from pathlib import Path
import random
import struct
import subprocess
import wave

from render_fixture import ROOT, render

DEFAULT_ROOT = Path('/run/media/dxy/Win11ProW X64/Users/DXY/Documents/Codex/2026-12-06/ke-yi/outputs/flydigi-stage1/extracted/{app}/config/x-haptics/dsp_profiles')


def write_fixture(path):
    random.seed(11)
    frames = []
    for i in range(48000 * 4):
        t = i / 48000.0
        if t < 1.0:
            value = 0.05 * math.sin(2 * math.pi * 180 * t)
        elif t < 2.0:
            value = 0.3 * random.uniform(-1, 1)
        elif t < 3.0:
            envelope = 0.3 + 0.7 * abs(math.sin(2 * math.pi * 4 * t))
            value = 0.2 * envelope * math.sin(2 * math.pi * 1900 * t)
        else:
            value = 0.0
        value = max(-0.95, min(0.95, value))
        frames.append(struct.pack('<hh', int(value * 32767), int(value * 32767)))
    with wave.open(str(path), 'wb') as handle:
        handle.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
        handle.writeframes(b''.join(frames))


def stats(data):
    values = [value[0] for value in struct.iter_unpack('<f', data)]
    count = len(values)
    mean_abs = sum(abs(v) for v in values) / max(1, count)
    rms = math.sqrt(sum(v * v for v in values) / max(1, count))
    return {'mean_abs': round(mean_abs, 6), 'rms': round(rms, 6),
            'nonzero': sum(1 for v in values if v != 0)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dsp-root', type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args()
    root = args.dsp_root
    fixture = ROOT / 'evidence' / 'preset-matrix-fixture.wav'
    fixture.parent.mkdir(exist_ok=True)
    write_fixture(fixture)
    result = {'classification': 'offline DSP only; no audio or motor playback; auto-gain excluded (stream-only)',
              'fixture': str(fixture), 'grips': [], 'triggers': []}
    for kind, key in (('grip_dsp', 'grips'), ('trigger_dsp', 'triggers')):
        for preset in sorted((root / kind).glob('*.json')):
            try:
                data, metadata = render(fixture, preset)
                entry = {'preset': preset.name, 'frames': metadata['motor_frames'],
                         'left_peak': round(metadata['left_peak'], 5),
                         'right_peak': round(metadata['right_peak'], 5)}
                entry.update(stats(data))
                result[key].append(entry)
            except subprocess.CalledProcessError as exc:
                result[key].append({'preset': preset.name, 'error': 'renderer rc ' + str(exc.returncode),
                                    'stderr': (exc.stderr or b'').decode(errors='replace').strip()[:240]})
            except Exception as exc:
                result[key].append({'preset': preset.name, 'error': str(exc)})
    out = ROOT / 'evidence' / ('preset-matrix-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
    out.mkdir(parents=True)
    (out / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(out)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
