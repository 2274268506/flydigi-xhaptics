#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare the three auto-gain presets on a synthetic mixed-loudness stream.

Creates a temporary null sink, plays a finite quiet->loud->moderate fixture and
runs the real-time renderer once per auto-gain preset. Never opens HID, never
changes the default sink/source.
"""
import argparse
import datetime
import json
import math
import os
from pathlib import Path
import re
import struct
import subprocess
import time
import wave

from pipewire_selfcheck import ROOT, defaults, nodes, run

DEFAULT_GRIP = Path('/run/media/dxy/Win11ProW X64/Users/DXY/Documents/Codex/2026-12-06/ke-yi/outputs/flydigi-stage1/extracted/{app}/config/x-haptics/dsp_profiles/grip_dsp/hpss-balanced.json')
DEFAULT_AG = Path('/run/media/dxy/Win11ProW X64/Users/DXY/Documents/Codex/2026-12-06/ke-yi/outputs/flydigi-stage1/extracted/{app}/config/x-haptics/dsp_profiles/auto_gain')

GAIN_RE = re.compile(r'auto-gain min=([+-]?[\d.]+) max=([+-]?[\d.]+) final=([+-]?[\d.]+)')


def parse_gain(stderr):
    match = GAIN_RE.search(stderr or '')
    if not match:
        return {}
    return {'min_db': float(match.group(1)), 'max_db': float(match.group(2)),
            'final_db': float(match.group(3))}


def output_stats(stdout):
    values = [value[0] for value in struct.iter_unpack('<f', stdout)]
    count = len(values)
    return {'frames': count // 2, 'peak': round(max((abs(v) for v in values), default=0.0), 5),
            'mean_abs': round(sum(abs(v) for v in values) / max(1, count), 6),
            'nonzero': sum(1 for v in values if v != 0)}


def write_fixture(path):
    random = __import__('random')
    random.seed(5)
    frames = []
    for i in range(48000 * 30):
        t = (i / 48000.0) % 6.0
        if t < 2.0:
            value = 0.05 * math.sin(2 * math.pi * 180 * t)
        elif t < 4.0:
            value = 0.7 * random.uniform(-1, 1)
        else:
            value = 0.2 * math.sin(2 * math.pi * 900 * t)
        frames.append(struct.pack('<hh', int(max(-0.95, min(0.95, value)) * 32767),
                                  int(max(-0.95, min(0.95, value)) * 32767)))
    with wave.open(str(path), 'wb') as handle:
        handle.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
        handle.writeframes(b''.join(frames))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--grip-preset', type=Path, default=DEFAULT_GRIP)
    parser.add_argument('--auto-gain-dir', type=Path, default=DEFAULT_AG)
    parser.add_argument('--seconds', type=int, default=5, choices=range(1, 9))
    args = parser.parse_args()
    out = ROOT / 'evidence' / ('auto-gain-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
    out.mkdir(parents=True)
    result = {'classification': 'real PipeWire capture of a synthetic fixture; no HID',
              'defaults_before': defaults(), 'grip_preset': str(args.grip_preset), 'presets': []}
    sink = 'flydigi_autogain_' + str(os.getpid())
    node = 'flydigi.autogain.' + str(os.getpid())
    module = None
    player = None
    try:
        fixture = out / 'fixture.wav'
        write_fixture(fixture)
        module = run(['pactl', 'load-module', 'module-null-sink', 'sink_name=' + sink,
                      'rate=48000', 'channels=2'])
        if not module.isdigit():
            raise ValueError('Invalid temporary module id')
        player = subprocess.Popen(['pw-play', '--target', sink, '-P',
            '{ application.name = "Flydigi AutoGain Fixture" node.name = "' + node +
            '" node.dont-fallback = true node.dont-reconnect = true }', str(fixture)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        serial = None
        for _ in range(40):
            serial = next((obj.get('info', {}).get('props', {}).get('object.serial') for obj in nodes()
                if obj.get('info', {}).get('props', {}).get('node.name') == node
                and obj.get('info', {}).get('props', {}).get('media.class') == 'Stream/Output/Audio'), None)
            if serial is not None:
                break
            time.sleep(0.05)
        if serial is None:
            raise RuntimeError('Fixture stream unavailable')
        result['serial'] = serial
        for ag in sorted(args.auto_gain_dir.glob('*.json')):
            cmd = [str(ROOT / 'build/native/xhaptics-render'), '-profile', str(args.grip_preset),
                   '-auto-gain', str(ag), '-stream', str(serial), '-duration', str(args.seconds) + 's']
            child = subprocess.run(cmd, capture_output=True, timeout=args.seconds + 10)
            entry = {'auto_gain': ag.name, 'returncode': child.returncode,
                     'gain': parse_gain(child.stderr.decode(errors='replace'))}
            if child.stdout:
                entry.update(output_stats(child.stdout))
            else:
                entry['stderr'] = child.stderr.decode(errors='replace').strip()[:200]
            result['presets'].append(entry)
    except Exception as exc:
        result['error'] = str(exc)
    finally:
        result['cleanup_errors'] = []
        if player is not None and player.poll() is None:
            player.terminate()
            try:
                player.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                player.kill()
                result['cleanup_errors'].append('player did not exit')
        if module is not None and module.isdigit():
            try:
                run(['pactl', 'unload-module', module])
            except Exception as exc:
                result['cleanup_errors'].append(str(exc))
        result['defaults_after'] = defaults()
        result['defaults_unchanged'] = result['defaults_before'] == result['defaults_after']
        result['temporary_nodes_removed'] = not any(obj.get('info', {}).get('props', {}).get('node.name') in
            (sink, sink + '.monitor', node) for obj in nodes())
        (out / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        print(out)
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
