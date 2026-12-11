#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Capture the playback stream and emit pVoice JSON lines for the voice gate.

Runs `pw-cat --record` on an explicitly selected playback stream or sink monitor, computes a
heuristic voice probability per 10 ms hop and prints one JSON object per line
to stdout, e.g. {"p_voice": 0.42}. Status goes to stderr. Pipe stdout into
`live_grip --voice-gate-fd 0`. This is a prototype detector, not a trained VAD.
"""
import argparse
import json
import math
import os
import select
import signal
import subprocess
import sys
import time

from live_grip import playback_nodes
from vad import VoiceDetector, VOICE_PROFILES

HOP = 480
CAPTURE_PROPERTIES = ('{ node.name = "flydigi.voice-detector" node.dont-fallback = true '
                      'node.dont-reconnect = true stream.capture.sink = true }')


def resolve_target(app, serial=None, source_mode='application'):
    if serial is not None and (isinstance(serial, bool) or not isinstance(serial, int) or serial <= 0):
        raise ValueError('serial must be a positive playback object serial')
    if source_mode != 'application':
        raise ValueError('Only selected application playback streams are supported')
    nodes = playback_nodes()
    expected = 'Stream/Output/Audio'
    matches = [n for n in nodes if n.get('media_class', 'Stream/Output/Audio') == expected
               and (n['serial'] == serial if serial is not None else n['app'] == app)]
    if len(matches) != 1:
        raise ValueError('Expected exactly one selected playback stream; no default-input fallback')
    return matches[0]


def capture_command(serial, sample_rate):
    return ['pw-cat', '--record', '--target', str(serial), '-P', CAPTURE_PROPERTIES,
            '--format', 'f32', '--channels', '1', '--channel-map', 'MONO',
            '--latency', '256', '--rate', str(sample_rate), '--raw', '-']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', type=int, help='Override the resolved playback serial')
    parser.add_argument('--app', default='Moonlight')
    parser.add_argument('--audio-source-mode', choices=('application', 'system'), default='application')
    parser.add_argument('--rate', type=int, default=48000)
    parser.add_argument('--hop', type=int, default=HOP)
    parser.add_argument('--alpha', type=float, default=0.75)
    parser.add_argument('--voice-profile', choices=VOICE_PROFILES, default='balanced')
    parser.add_argument('--seconds', type=float, default=0, help='Stop after N seconds; 0 = until interrupted')
    args = parser.parse_args()
    try:
        if not math.isfinite(args.seconds) or args.seconds < 0:
            raise ValueError('seconds must be finite and nonnegative')
        detector = VoiceDetector(sample_rate=args.rate, hop=args.hop, alpha=args.alpha, profile=args.voice_profile)
        target = resolve_target(args.app, args.serial, args.audio_source_mode)
    except ValueError as exc:
        parser.error(str(exc))
    serial = target['serial']
    print(f'VOICE_DETECT_BEGIN serial={serial} rate={args.rate} hop={args.hop}', file=sys.stderr, flush=True)
    cmd = capture_command(serial, args.rate)
    started = time.monotonic()
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    hops = 0
    failure = None
    child = None
    try:
        # Revalidate immediately before launching; pw-cat's properties protect
        # the remaining selection/open race without ever falling back.
        current = resolve_target(args.app, serial, args.audio_source_mode)
        if current != target:
            raise ValueError('Selected playback identity changed before VAD capture')
        child = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=sys.stderr)
        os.set_blocking(child.stdout.fileno(), False)
        while not stopped:
            if args.seconds and time.monotonic() - started >= args.seconds:
                break
            ready, _, _ = select.select([child.stdout], [], [], 0.1)
            if child.stdout in ready:
                try:
                    data = os.read(child.stdout.fileno(), 8192)
                except BlockingIOError:
                    continue
                if not data:
                    break
                for probability in detector.feed(data):
                    hops += 1
                    try:
                        print(json.dumps({'p_voice': round(probability, 4),
                                          'monotonic_ns': time.monotonic_ns()}, allow_nan=False), flush=True)
                    except BrokenPipeError:
                        sink = os.open(os.devnull, os.O_WRONLY)
                        try:
                            os.dup2(sink, sys.stdout.fileno())
                        finally:
                            os.close(sink)
                        stopped = True
                        break
            if child.poll() is not None:
                break
    except (ValueError, OSError) as exc:
        failure = str(exc)
    finally:
        if child is not None and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=3)
        if child is not None:
            child.stdout.close()
    intentional = stopped or (args.seconds and time.monotonic() - started >= args.seconds)
    code = child.returncode if child is not None else None
    print(f'VOICE_DETECT_END hops={hops} child_rc={code} error={failure!r} {detector.stats()}', file=sys.stderr, flush=True)
    if failure is not None:
        return 1
    if intentional:
        return 0
    return 0 if code == 0 else 1


if __name__ == '__main__':
    raise SystemExit(main())
