#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Capture-only dual-DSP check: grip preset plus a trigger-column preset.

Creates a temporary null sink and a finite synthetic stream, then runs the live
owner against the same playback serial twice (grip and trigger presets). No HID
device is opened, no motor output is sent and the user's default audio nodes
must stay unchanged. This validates concurrent capture, trigger routing and
prefill behaviour; it does not validate trigger feel on hardware.
"""
import argparse
import datetime
import json
import math
import os
from pathlib import Path
import random
import struct
import subprocess
import sys
import time
import wave

from pipewire_selfcheck import ROOT, defaults, nodes, run

FIXTURE_SECONDS = 8
SAMPLE_RATE = 48000


def write_fixture(path):
    # Periodic broadband bursts over a low body; audible content is not needed.
    random.seed(7)
    frames = []
    for i in range(SAMPLE_RATE * FIXTURE_SECONDS):
        t = i / SAMPLE_RATE
        burst = 0.45 if (t % 0.5) < 0.04 else 0.0
        body = 0.25 if int(t * 2) % 2 == 0 else 0.0
        value = max(-0.9, min(0.9, 0.3 * math.sin(2 * math.pi * 120 * t)
                              + burst * random.uniform(-1, 1) + body * 0.1))
        frames.append(struct.pack('<hh', int(value * 32767), int(value * 32767)))
    with wave.open(str(path), 'wb') as handle:
        handle.setparams((2, 2, SAMPLE_RATE, 0, 'NONE', 'not compressed'))
        handle.writeframes(b''.join(frames))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--grip-preset', required=True, type=Path)
    parser.add_argument('--trigger-preset', required=True, type=Path)
    parser.add_argument('--auto-gain', type=Path)
    parser.add_argument('--seconds', type=int, default=2, choices=range(1, 9))
    args = parser.parse_args()
    for path in (args.grip_preset, args.trigger_preset):
        if not path.is_file():
            parser.error('Preset is unavailable: ' + str(path))
    if args.auto_gain is not None and not args.auto_gain.is_file():
        parser.error('Auto-gain preset is unavailable: ' + str(args.auto_gain))

    out = ROOT / 'evidence' / ('live-trigger-' + datetime.datetime.now(datetime.timezone.utc)
                               .strftime('%Y%m%dT%H%M%S.%fZ'))
    out.mkdir(parents=True)
    result = {'classification': 'capture-only dual DSP (grip + trigger), no HID opened',
              'defaults_before': defaults(), 'cleanup_errors': []}
    sink = 'flydigi_trigger_' + str(os.getpid())
    node = 'flydigi.trigger.' + str(os.getpid())
    module = None
    player = None
    try:
        if any(n.get('info', {}).get('props', {}).get('media.class') == 'Stream/Output/Audio' for n in nodes()):
            raise ValueError('Unexpected playback active; run this isolated check without a game stream')
        fixture = out / 'fixture.wav'
        write_fixture(fixture)
        module = run(['pactl', 'load-module', 'module-null-sink', 'sink_name=' + sink,
                      'rate=' + str(SAMPLE_RATE), 'channels=2'])
        if not module.isdigit():
            raise ValueError('Invalid temporary module id')
        player = subprocess.Popen(['pw-play', '--target', sink, '-P',
            '{ application.name = "Flydigi Trigger Fixture" node.name = "' + node +
            '" node.dont-fallback = true node.dont-reconnect = true }', str(fixture)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        serial = None
        for _ in range(40):
            serial = next((n.get('info', {}).get('props', {}).get('object.serial') for n in nodes()
                if n.get('info', {}).get('props', {}).get('node.name') == node
                and n.get('info', {}).get('props', {}).get('media.class') == 'Stream/Output/Audio'), None)
            if serial is not None:
                break
            time.sleep(0.05)
        if serial is None:
            raise ValueError('Fixture stream unavailable')
        result['serial'] = serial
        cmd = [sys.executable, str(ROOT / 'tools/live_grip.py'), '--serial', str(serial),
               '--preset', str(args.grip_preset), '--trigger-preset', str(args.trigger_preset),
               '--seconds', str(args.seconds), '--label', 'Dual DSP capture only; synthetic fixture; no HID']
        if args.auto_gain is not None:
            cmd += ['--auto-gain', str(args.auto_gain), '--trigger-auto-gain', str(args.auto_gain)]
        child = subprocess.run(cmd, capture_output=True, text=True, timeout=args.seconds + 15)
        (out / 'stdout.log').write_text(child.stdout + child.stderr)
        paths = [Path(line) / 'result.json' for line in child.stdout.splitlines()
                 if line.startswith(str(ROOT / 'evidence/live-grip-'))]
        if len(paths) != 1:
            raise ValueError('No unambiguous live result')
        live = json.loads(paths[0].read_text())
        result.update(child_evidence=str(paths[0]), returncode=child.returncode,
                      stop_reason=live.get('stop_reason'), reports_sent=live.get('reports_sent'),
                      trigger_output=live.get('trigger_output'), trigger_routes=live.get('trigger_routes'),
                      trigger_queue=live.get('trigger_queue'), trigger_output_peak=live.get('trigger_output_peak'),
                      grip_queue=live.get('queue'), error=live.get('error'))
        queues = [result.get('grip_queue') or {}, result.get('trigger_queue') or {}]
        result['passed'] = (child.returncode == 0 and result['stop_reason'] == 'duration_limit'
                            and result['trigger_output'] is True
                            and (result['trigger_queue'] or {}).get('received', 0) > 0
                            and all(q.get('dropped', 0) == 0 for q in queues))
    except Exception as exc:
        result['error'] = str(exc)
        result['passed'] = False
    finally:
        if player is not None and player.poll() is None:
            player.terminate()
            try:
                player.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                player.kill()
        if module is not None and module.isdigit():
            try:
                run(['pactl', 'unload-module', module])
            except Exception as exc:
                result['cleanup_errors'].append(str(exc))
        result['defaults_after'] = defaults()
        result['defaults_unchanged'] = result['defaults_before'] == result['defaults_after']
        result['temporary_nodes_removed'] = not any(n.get('info', {}).get('props', {}).get('node.name') in
            (sink, sink + '.monitor', node) for n in nodes())
        (out / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        print(out)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not result.get('passed') or not result['defaults_unchanged']
               or not result['temporary_nodes_removed'] or bool(result['cleanup_errors']))


if __name__ == '__main__':
    raise SystemExit(main())
