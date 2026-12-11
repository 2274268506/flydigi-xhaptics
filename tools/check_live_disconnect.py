#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Human-observed physical unplug test with a private silent playback fixture.

No Moonlight restart or audio default change. --run is required for hardware.
The live owner still validates model/UUID/firmware/RAM and caps sample amplitude.
"""
import argparse
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import wave

from pipewire_selfcheck import ROOT, run, defaults, nodes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('wav', type=Path)
    parser.add_argument('--run', action='store_true')
    args = parser.parse_args()
    if not args.run:
        print('Plan only. --run starts a bounded physical grip test; unplug after feeling vibration.')
        return 0
    profile = json.loads((ROOT / 'profiles/generic-audio-trigger-candidate.json').read_text())
    out = ROOT / 'evidence' / ('live-disconnect-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
    out.mkdir(parents=True)
    result = {'classification': 'real physical unplug with real PipeWire synthetic fixture; not Moonlight/game feedback',
              'defaults_before': defaults(), 'cleanup_errors': []}
    module = None; player = None
    sink = 'flydigi_disconnect_' + str(os.getpid())
    node_name = 'flydigi.disconnect.' + str(os.getpid())
    try:
        if any(n.get('info', {}).get('props', {}).get('media.class') == 'Stream/Output/Audio' for n in nodes()):
            raise ValueError('Unexpected playback active; run this isolated test with Moonlight disconnected')
        with wave.open(str(args.wav), 'rb') as w:
            if (w.getnchannels(), w.getframerate(), w.getsampwidth()) != (2, 48000, 2) or not 1 <= w.getnframes() <= 288000:
                raise ValueError('Expected nonempty stereo 48kHz 16-bit fixture <=6s')
            pcm = w.readframes(w.getnframes())
        source = bytes(48000 * 4 * 2) + (pcm * ((48000 * 4 * 18 + len(pcm) - 1) // len(pcm)))[:48000 * 4 * 18]
        fixture = out / 'source.wav'
        with wave.open(str(fixture), 'wb') as w:
            w.setparams((2, 2, 48000, 0, 'NONE', 'not compressed')); w.writeframes(source)
        module = run(['pactl', 'load-module', 'module-null-sink', 'sink_name=' + sink, 'rate=48000', 'channels=2'])
        if not module.isdigit(): raise ValueError('Invalid temporary module id')
        player = subprocess.Popen(['pw-play', '--target', sink, '-P',
            '{ application.name = "Flydigi Disconnect Fixture" node.name = "' + node_name + '" node.dont-fallback = true node.dont-reconnect = true }',
            str(fixture)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        serial = None
        for _ in range(30):
            serial = next((n.get('info', {}).get('props', {}).get('object.serial') for n in nodes()
                if n.get('info', {}).get('props', {}).get('node.name') == node_name
                and n.get('info', {}).get('props', {}).get('media.class') == 'Stream/Output/Audio'), None)
            if serial is not None: break
            time.sleep(0.05)
        if serial is None: raise ValueError('Fixture stream unavailable')
        cmd = [sys.executable, str(ROOT / 'tools/live_grip.py'), '--serial', str(serial),
               '--preset', profile['preset'], '--auto-gain', profile['auto_gain'],
               '--baseline', str(ROOT / profile['baseline']), '--gain', str(profile['gain']),
               '--seconds', '30', '--label', 'Physical disconnect with synthetic PipeWire stream', '--run']
        child = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        lines = []
        for line in child.stdout:
            lines.append(line); print(line, end='', flush=True)
        child.wait(timeout=10)
        (out / 'stdout.log').write_text(''.join(lines))
        paths = [Path(line.strip()) / 'result.json' for line in lines if line.startswith(str(ROOT / 'evidence/live-grip-'))]
        if len(paths) != 1: raise ValueError('No unambiguous live output evidence')
        data = json.loads(paths[0].read_text())
        result.update(child_evidence=str(paths[0]), child_returncode=child.returncode,
                      encoded_active_reports=data.get('nonzero_reports'), output_error=data.get('error'),
                      device_loss_recorded=data.get('cleanup_unavailable_device_lost'),
                      physical_stop_observation='pending user report',
                      device_loss_after_active_output=bool(data.get('nonzero_reports', 0) > 0 and data.get('cleanup_unavailable_device_lost')))
    except Exception as exc:
        result['error'] = str(exc)
    finally:
        if player is not None and player.poll() is None:
            player.terminate()
            try: player.communicate(timeout=3)
            except subprocess.TimeoutExpired: result['cleanup_errors'].append('Fixture player did not terminate')
        if module is not None and module.isdigit():
            try: run(['pactl', 'unload-module', module])
            except Exception as exc: result['cleanup_errors'].append(str(exc))
        result['defaults_after'] = defaults()
        result['defaults_unchanged'] = result['defaults_before'] == result['defaults_after']
        result['temporary_nodes_removed'] = not any(n.get('info', {}).get('props', {}).get('node.name') in
            (sink, sink + '.monitor', node_name) for n in nodes())
        (out / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        print(out); print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not result.get('device_loss_after_active_output') or bool(result['cleanup_errors']) or not result['temporary_nodes_removed'] or not result['defaults_unchanged'])


if __name__ == '__main__':
    raise SystemExit(main())
