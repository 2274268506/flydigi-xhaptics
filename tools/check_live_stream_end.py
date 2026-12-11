#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Test real playback disappearance with an isolated finite fixture; no HID."""
import argparse
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from pipewire_selfcheck import ROOT, run, defaults, nodes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('wav', type=Path)
    parser.add_argument('--preset', required=True, type=Path)
    args = parser.parse_args()
    out = ROOT / 'evidence' / ('live-stream-end-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
    out.mkdir(parents=True)
    result = {'classification': 'real PipeWire fixture disappearance, capture-only; not Moonlight/game/HID test',
              'defaults_before': defaults(), 'cleanup_errors': []}
    module = None
    player = None
    sink = 'flydigi_stream_end_' + str(os.getpid())
    node_name = 'flydigi.end.' + str(os.getpid())
    try:
        module = run(['pactl', 'load-module', 'module-null-sink', 'sink_name=' + sink, 'rate=48000', 'channels=2'])
        if not module.isdigit():
            raise ValueError('Invalid temporary module id')
        player = subprocess.Popen(['pw-play', '--target', sink, '-P',
            '{ application.name = "Flydigi Finite Fixture" node.name = "' + node_name + '" node.dont-fallback = true node.dont-reconnect = true }',
            str(args.wav)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        serial = None
        for _ in range(30):
            serial = next((n.get('info', {}).get('props', {}).get('object.serial') for n in nodes()
                if n.get('info', {}).get('props', {}).get('node.name') == node_name
                and n.get('info', {}).get('props', {}).get('media.class') == 'Stream/Output/Audio'), None)
            if serial is not None:
                break
            time.sleep(0.05)
        if serial is None:
            raise ValueError('Finite fixture did not become a playback stream')
        result['serial'] = serial
        child = subprocess.run([sys.executable, str(ROOT / 'tools/live_grip.py'), '--serial', str(serial),
            '--preset', str(args.preset), '--seconds', '10', '--label', 'Synthetic finite playback; no game'],
            capture_output=True, text=True, timeout=18)
        (out / 'stdout.log').write_text(child.stdout + child.stderr)
        paths = [Path(line) / 'result.json' for line in child.stdout.splitlines()
                 if line.startswith(str(ROOT / 'evidence/live-grip-'))]
        if len(paths) != 1:
            raise ValueError('No unambiguous live capture result')
        live = json.loads(paths[0].read_text())
        result['child_evidence'] = str(paths[0])
        result['returncode'] = child.returncode
        result['stop_reason'] = live.get('stop_reason')
        result['elapsed_ms'] = live.get('elapsed_ms')
        result['passed'] = (child.returncode == 0 and live.get('stop_reason') in
            ('selected_playback_disappeared', 'renderer_eof', 'audio_stalled') and
            live.get('elapsed_ms', 10000) < 10000 and live.get('reports_sent') == 0 and not live.get('trace'))
    except Exception as exc:
        result['error'] = str(exc)
    finally:
        if player is not None and player.poll() is None:
            player.terminate()
            try:
                player.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                result['cleanup_errors'].append('Finite player did not terminate')
        if module is not None and module.isdigit():
            try:
                run(['pactl', 'unload-module', module])
            except Exception as exc:
                result['cleanup_errors'].append(str(exc))
        result['defaults_after'] = defaults()
        result['defaults_unchanged'] = result['defaults_before'] == result['defaults_after']
        result['temporary_nodes_removed'] = not any(n.get('info', {}).get('props', {}).get('node.name') in
            (sink, sink + '.monitor', node_name) for n in nodes())
        (out / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        print(out)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not result.get('passed') or not result['defaults_unchanged'] or not result['temporary_nodes_removed'] or bool(result['cleanup_errors']))


if __name__ == '__main__':
    raise SystemExit(main())
