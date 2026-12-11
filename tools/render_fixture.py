#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Render a bounded stereo WAV into motor samples; never opens a controller."""
import argparse
import datetime
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import math
import wave

ROOT = Path(__file__).resolve().parents[1]


def render(wav, preset, auto_gain=None):
    with wave.open(str(wav), 'rb') as source:
        if (source.getnchannels(), source.getframerate(), source.getsampwidth()) != (2, 48000, 2):
            raise ValueError('Fixture must be stereo 48kHz 16-bit PCM WAV')
        if not 1 <= source.getnframes() <= 48000 * 6:
            raise ValueError('Fixture must be nonempty and at most 6 seconds')
        count = source.getnframes()
        pcm = source.readframes(count)
    cmd = [str(ROOT / 'build/native/xhaptics-render'), '-profile', str(preset)]
    if auto_gain:
        cmd += ['-auto-gain', str(auto_gain)]
    result = subprocess.run(cmd, input=pcm, capture_output=True, check=True, timeout=20)
    if not result.stdout or len(result.stdout) % 8 or len(result.stdout) > 6500 * 8:
        raise ValueError('Renderer produced an invalid bounded stereo motor stream')
    values = [x[0] for x in struct.iter_unpack('<f', result.stdout)]
    if any(not math.isfinite(v) or abs(v) > 1 for v in values):
        raise ValueError('Renderer produced nonfinite or unlimited samples')
    metadata = {'classification': 'offline DSP only; no audio or motor playback',
                'renderer_revision': '585ddf88bcc19ed308b9cbb91f921e225b8828dc',
                'input': str(wav), 'input_pcm_frames': count,
                'input_sha256': hashlib.sha256(wav.read_bytes()).hexdigest(),
                'preset': str(preset), 'preset_sha256': hashlib.sha256(preset.read_bytes()).hexdigest(),
                'auto_gain': str(auto_gain) if auto_gain else None,
                'auto_gain_sha256': hashlib.sha256(auto_gain.read_bytes()).hexdigest() if auto_gain else None,
                'motor_frames': len(values) // 2, 'sample_rate': 1000,
                'left_peak': max(map(abs, values[::2])), 'right_peak': max(map(abs, values[1::2])),
                'output_sha256': hashlib.sha256(result.stdout).hexdigest(), 'stderr': result.stderr.decode()}
    return result.stdout, metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('wav', type=Path)
    parser.add_argument('--preset', required=True, type=Path)
    parser.add_argument('--auto-gain', type=Path)
    args = parser.parse_args()
    data, metadata = render(args.wav, args.preset, args.auto_gain)
    out = ROOT / 'evidence' / ('render-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
    out.mkdir(parents=True)
    (out / 'grips.f32le').write_bytes(data)
    (out / 'result.json').write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + '\n')
    print(out)
    print(json.dumps(metadata, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
