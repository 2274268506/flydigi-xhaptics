#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Real local PipeWire test using our own silent-sink fixture, never a game.

Creates a temporary null sink, explicitly routes only its player there, compares
live DSP with replay, then removes the player/sink. Never opens HID or changes
default sink/source. A passing Go command with a skipped test is not acceptance.
"""
import argparse
import datetime
import json
import os
from pathlib import Path
import subprocess
import time
import wave

ROOT = Path(__file__).resolve().parents[1]


def run(args, **kwargs):
    return subprocess.run(args, capture_output=True, text=True, check=True, timeout=30, **kwargs).stdout.strip()


def defaults():
    return {kind: run(['pactl', 'get-default-' + kind]) for kind in ('sink', 'source')}


def nodes():
    return json.loads(run(['pw-dump']))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('wav', type=Path)
    parser.add_argument('--preset', required=True, type=Path)
    args = parser.parse_args()
    out = ROOT / 'evidence' / ('pipewire-selfcheck-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
    out.mkdir(parents=True)
    result = {'classification': 'local real PipeWire capture of synthetic fixture; not game or motor testing',
              'hid_opened': False, 'microphone_captured': False, 'defaults_before': defaults()}
    player = None
    module = None
    sink = 'flydigi_xhaptics_test_' + str(os.getpid())
    node_name = 'flydigi.fixture.' + str(os.getpid())
    try:
        with wave.open(str(args.wav), 'rb') as w:
            if (w.getnchannels(), w.getframerate(), w.getsampwidth()) != (2, 48000, 2):
                raise ValueError('Expected stereo 48kHz 16-bit fixture')
            if not 1 <= w.getnframes() <= 48000 * 6:
                raise ValueError('Expected fixture of at most 6 seconds')
            pcm = w.readframes(w.getnframes())
        # A finite 20s source gives the 10s replay check time to start.
        pcm = bytes(48000 * 4 * 2) + (pcm * ((48000 * 4 * 18 + len(pcm) - 1) // len(pcm)))[:48000 * 4 * 18]
        fixture = out / 'silent-sink-source.wav'
        with wave.open(str(fixture), 'wb') as w:
            w.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
            w.writeframes(pcm)
        module = run(['pactl', 'load-module', 'module-null-sink', 'sink_name=' + sink,
                      'rate=48000', 'channels=2', 'sink_properties=device.description=Flydigi-XHaptics-Test'])
        if not module.isdigit():
            raise ValueError('Invalid temporary module id')
        result['temporary_module_id'] = module
        player = subprocess.Popen(['pw-play', '--target', sink, '-P',
            '{ application.name = "Flydigi XHaptics Fixture" node.name = "' + node_name + '" node.dont-fallback = true node.dont-reconnect = true }',
            str(fixture)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        selected = None
        for _ in range(30):
            for obj in nodes():
                props = obj.get('info', {}).get('props', {})
                if props.get('node.name') == node_name and props.get('media.class') == 'Stream/Output/Audio':
                    selected = {'object_id': obj['id'], 'serial': props['object.serial'],
                                'class': props['media.class'], 'node_name': node_name}
            if selected:
                break
            if player.poll() is not None:
                raise RuntimeError('Fixture player exited: ' + player.stderr.read())
            time.sleep(0.1)
        if not selected:
            raise RuntimeError('Fixture playback stream not found')
        result['selected_stream'] = selected
        env = dict(os.environ, XHAPTICS_TEST_SERIAL=str(selected['serial']), XHAPTICS_TEST_PROFILE=str(args.preset))
        check = subprocess.run(['go', 'test', '-count=1', '-v', '-run', '^TestPipeWireReplay$', './cmd/xhaptics-render'],
            cwd=ROOT / 'reference/openflydigi/xhaptics', env=env, capture_output=True, text=True, timeout=25)
        (out / 'replay-test.log').write_text(check.stdout + check.stderr)
        result['replay_returncode'] = check.returncode
        result['replay_passed_without_skip'] = check.returncode == 0 and '--- PASS: TestPipeWireReplay' in check.stdout and '--- SKIP:' not in check.stdout
        # Verify capture refuses a source serial at the playback-selection gate.
        source_serial = next((obj.get('info', {}).get('props', {}).get('object.serial') for obj in nodes()
            if obj.get('info', {}).get('props', {}).get('media.class') == 'Audio/Source'), None)
        if source_serial is not None:
            negative = subprocess.run([str(ROOT / 'build/native/xhaptics-render'), '-profile', str(args.preset),
                '-stream', str(source_serial), '-duration', '2s'], capture_output=True, timeout=3)
            result['source_serial_refused_before_capture'] = negative.returncode != 0 and b'no playback stream' in negative.stderr and not negative.stdout
            result['source_refusal_returncode'] = negative.returncode
            result['source_refusal_stderr'] = negative.stderr.decode()
            result['source_refusal_stdout_bytes'] = len(negative.stdout)
        else:
            result['source_serial_refused_before_capture'] = None
    except Exception as exc:
        result['error'] = str(exc)
    finally:
        result['cleanup_errors'] = []
        if player is not None and player.poll() is None:
            player.terminate()
            try:
                _, stderr = player.communicate(timeout=3)
                result['player_stderr'] = stderr
            except subprocess.TimeoutExpired:
                result['cleanup_errors'].append('Fixture player did not exit after SIGTERM')
        if module is not None and module.isdigit():
            try:
                run(['pactl', 'unload-module', module])
            except Exception as exc:
                result['cleanup_errors'].append(str(exc))
        result['temporary_nodes_removed'] = not any(obj.get('info', {}).get('props', {}).get('node.name') in (sink, sink + '.monitor', node_name) for obj in nodes())
        result['defaults_after'] = defaults()
        result['defaults_unchanged'] = result['defaults_before'] == result['defaults_after']
        (out / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        print(out)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not result.get('replay_passed_without_skip') or not result['defaults_unchanged'] or bool(result['cleanup_errors']) or not result['temporary_nodes_removed'] or result.get('source_serial_refused_before_capture') is False)


if __name__ == '__main__':
    raise SystemExit(main())
