#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fixed-amplitude grip level probe: ONE level per invocation, at most 30 s, grips only.

Purpose: find the weakest level you can feel (dead zone) and how strong is still
acceptable, one 10 s step at a time, without changing the project's runtime cap.

The amplitude is given as an *encoded level* N (1..MAX_LEVEL): the wire byte swings
128 +/- N, i.e. amplitude N/127.5. The elevated ceiling lives only in this tool
(PROBE_AMPLITUDE_MAX); safety_limits.SAMPLE_CAP, live_grip and every profile stay as
they are. Trigger column and the other grip stay neutral. Output reuses grip_probe's
verified transport: exact baseline / identity / RAM match, only pre-planned frames
may be written, 24 ms scheduling abort, neutral + disable + restore on every exit.

Without --run nothing is opened. --run also needs --moonlight-rumble-off.
"""
import argparse
import datetime
import json
import math
import os
from pathlib import Path
import signal
import sys
import time

from grip_probe import Volatile, planned_frames, read_ram_verified, cleanup_output
from readonly_snapshot import ROOT
from controller_selection import open_verified_controller, identity_matches
from safety_limits import SAMPLE_CAP, WIRE_CEILING
from flydigi import gpa6

PROBE_AMPLITUDE_MAX = 0.30          # ceiling chosen by the user; this tool only
MAX_LEVEL = int(PROBE_AMPLITUDE_MAX * 127.5)      # 38 -> amplitude 0.298; level 39 would be 0.306
CONFIRM_ABOVE_LEVEL = 25            # the first approved ceiling (0.196); above it a typed confirmation is required
HIGH_LEVEL_MAX_SECONDS = 10         # above CONFIRM_ABOVE_LEVEL one step lasts at most this long
RUNTIME_CAP = SAMPLE_CAP            # single source: the project's runtime cap
if PROBE_AMPLITUDE_MAX > WIRE_CEILING:
    raise ValueError('probe ceiling %s exceeds the wire admission ceiling %s' % (PROBE_AMPLITUDE_MAX, WIRE_CEILING))
MAX_SECONDS = 30
DEFAULT_SECONDS = 10
FREQUENCY_HZ = 80
FADE_MS = 250
TICK = 0.008
LADDER = (1, 2, 3, 4, 6, 8, 10, 13, 16, 19, 22, 25, 28, 31, 35, 38)
SIDES = ('left', 'right', 'both')


def level_amplitude(level):
    return level / 127.5


def check_level(level):
    if isinstance(level, bool) or not isinstance(level, int) or not 1 <= level <= MAX_LEVEL:
        raise ValueError('level must be an integer within 1..%d (amplitude <= %.3f)' % (MAX_LEVEL, level_amplitude(MAX_LEVEL)))
    return level


def check_seconds(seconds):
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) \
            or not 1 <= seconds <= MAX_SECONDS:
        raise ValueError('seconds must be within 1..%d' % MAX_SECONDS)
    return seconds


def check_high_level(level, seconds, confirm_level):
    """Levels above CONFIRM_ABOVE_LEVEL need --confirm-level equal to the level and at most 10 s.

    The confirmation guards against a mistyped extra digit (4 -> 45).
    """
    if level <= CONFIRM_ABOVE_LEVEL:
        return
    if confirm_level != level:
        raise ValueError('level %d is above %d: add --confirm-level %d to confirm it is intended' % (level, CONFIRM_ABOVE_LEVEL, level))
    if seconds > HIGH_LEVEL_MAX_SECONDS:
        raise ValueError('above level %d one step is limited to %d s' % (CONFIRM_ABOVE_LEVEL, HIGH_LEVEL_MAX_SECONDS))


def plan_level_frames(level, side, seconds=DEFAULT_SECONDS, frequency=FREQUENCY_HZ, fade_ms=FADE_MS):
    """Return ``(frames, info)`` for one fixed level. Pure: no device access.

    The first and last ``fade_ms`` ramp linearly so the step does not start or stop abruptly.
    """
    check_level(level)
    check_seconds(seconds)
    if side not in SIDES:
        raise ValueError('side must be left, right or both')
    amplitude = level_amplitude(level)
    count = int(round(seconds * 1000)) // 8 * 8
    fade = max(1, int(fade_ms))
    samples = []
    for i in range(count):
        envelope = min(1.0, i / fade, (count - 1 - i) / fade)
        samples.append(amplitude * envelope * math.sin(2 * math.pi * frequency * i / 1000))
    zeros = [0.0] * 8
    frames = []
    for start in range(0, count, 8):
        chunk = samples[start:start + 8]
        frames.append(gpa6.waveform(zeros, chunk if side in ('left', 'both') else zeros,
                                    chunk if side in ('right', 'both') else zeros, selector=3))
    peak = max(max(abs(b - 128) for b in f[5:29]) for f in frames)
    if peak > level:
        raise ValueError('encoded peak %d exceeds the requested level %d' % (peak, level))
    return frames, {'level': level, 'amplitude': amplitude, 'side': side, 'seconds': count / 1000,
                    'frames': len(frames), 'frequency_hz': frequency, 'fade_ms': fade,
                    'max_encoded_offset': peak, 'times_runtime_cap': amplitude / RUNTIME_CAP}


def stream_frames(send, frames, is_stopped, result, clock=time.monotonic, sleep=time.sleep):
    """Send one frame per 8 ms tick; abort instead of replaying a backlog if 24 ms late."""
    duration = len(frames) * TICK
    started = clock()
    result['stream_start_monotonic_ns'] = time.monotonic_ns()
    result['max_host_lateness_ms'] = 0.0
    result['reports_sent'] = 0
    for i, frame in enumerate(frames):
        if is_stopped():
            break
        remaining = started + i * TICK - clock()
        if remaining > 0:
            sleep(remaining)
        if is_stopped():
            break
        late = clock() - (started + i * TICK)
        result['max_host_lateness_ms'] = max(result['max_host_lateness_ms'], late * 1000)
        if late > 0.024:
            raise RuntimeError('Host scheduling more than 24ms late; aborting instead of replaying backlog')
        send(frame)
        result['reports_sent'] += 1
    if not is_stopped():
        remaining = started + duration - clock()
        if remaining > 0:
            sleep(remaining)
    result['elapsed_ms'] = (clock() - started) * 1000
    result['stream_end_monotonic_ns'] = time.monotonic_ns()


def print_levels():
    print('level  amplitude  x runtime cap(%.2f)  note' % RUNTIME_CAP)
    for level in LADDER:
        note = ('the old runtime cap (0.10)' if level == 13
                else 'last level without --confirm-level' if level == CONFIRM_ABOVE_LEVEL
                else 'needs --confirm-level, max %d s' % HIGH_LEVEL_MAX_SECONDS if level > CONFIRM_ABOVE_LEVEL else '')
        if level == MAX_LEVEL:
            note = 'probe ceiling, equals the runtime cap; ' + note
        print('%5d  %9.4f  %14.2f      %s' % (level, level_amplitude(level), level_amplitude(level) / RUNTIME_CAP, note))


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--baseline', type=Path, help='read-only snapshot.json (required with --run or for the plan)')
    parser.add_argument('--level', type=int, help='encoded level 1..%d' % MAX_LEVEL)
    parser.add_argument('--side', choices=SIDES, default='left')
    parser.add_argument('--seconds', type=float, default=DEFAULT_SECONDS, help='1..%d, default %d' % (MAX_SECONDS, DEFAULT_SECONDS))
    parser.add_argument('--confirm-level', type=int, help='must equal --level when it is above %d' % CONFIRM_ABOVE_LEVEL)
    parser.add_argument('--list-levels', action='store_true', help='print the suggested ladder and exit; nothing is opened')
    parser.add_argument('--run', action='store_true', help='actually drive the grip; otherwise print the plan only')
    parser.add_argument('--moonlight-rumble-off', action='store_true',
                        help='assert that native Moonlight rumble is off (required with --run)')
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.list_levels:
        print_levels()
        return 0
    if args.level is None or args.baseline is None:
        parser.error('--level and --baseline are required')
    try:
        check_level(args.level)
        check_seconds(args.seconds)
        check_high_level(args.level, args.seconds, args.confirm_level)
    except ValueError as exc:
        parser.error(str(exc))
    if args.run and not args.moonlight_rumble_off:
        parser.error('--run requires --moonlight-rumble-off')
    if os.environ.get('FLYDIGI_MOCK_BUS'):
        parser.error('Hardware probe refuses FLYDIGI_MOCK_BUS; no device opened')
    baseline = json.loads(args.baseline.read_text())
    info = baseline['info']
    if not baseline.get('consistent') or info['device_type'] != 153 or info['features_raw'] != 0x9f \
            or info['firmware'][0] != 0x9086:
        raise SystemExit('Baseline is not the locally identified SKU153 / 9.0.8.6 / 0x9f; output refused')
    setup, _, neutral, disable, restores = planned_frames(bytes.fromhex(baseline['ram']['6']['hex']), args.side)
    frames, plan = plan_level_frames(args.level, args.side, args.seconds)
    print('EXPERIMENTAL: %s grip, level %d (amplitude %.4f = x%.2f of runtime cap %.2f), %.0f s, %d Hz; trigger neutral' % (
        args.side, args.level, plan['amplitude'], plan['times_runtime_cap'], RUNTIME_CAP, plan['seconds'], FREQUENCY_HZ), flush=True)
    if not args.run:
        print('Plan only. No controller opened. Use --run --moonlight-rumble-off to execute.')
        return 0
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    result = {'classification': 'local-hardware-level-probe; sensation and temperature require user observation',
              'plan': plan, 'runtime_cap_unchanged': RUNTIME_CAP, 'probe_amplitude_max': PROBE_AMPLITUDE_MAX,
              'moonlight_rumble_off_asserted': True, 'trigger_waveform_enabled': False,
              'baseline': str(args.baseline), 'cleanup_errors': [], 'ram_unchanged': None}
    audit = None
    try:
        with open_verified_controller(baseline) as ctrl:
            result['resolved_device'] = ctrl.path
            audit = Volatile(ctrl, setup + frames + [neutral] + disable + restores)
            protocol = gpa6.Protocol(audit)
            with ctrl.claim():
                current = protocol.info()
                if (not identity_matches(current, info) or protocol.uid() != baseline['uid_before'] or
                        list(protocol.config_state()) != baseline['status_before']):
                    raise ValueError('Identity, firmware, slot or configuration fingerprint changed; output refused')
                before = read_ram_verified(protocol, baseline)
                audit.admitted = True
                try:
                    for frame in setup:
                        protocol.ctrl.send(ctrl.report_layout.wrap(frame), wait=0)
                    print('STREAM_BEGIN', flush=True)      # no metadata reads during waveform delivery
                    stream_frames(lambda frame: protocol.ctrl.send(ctrl.report_layout.wrap(frame), wait=0),
                                  frames, lambda: stopped, result)
                finally:
                    cleanup_output(audit, ctrl, protocol, baseline, before, neutral, disable, restores, result)
                after = {key: protocol.read_ram(int(key)) for key in before}
                result['ram_unchanged'] = before == after
                result['config_state_after'] = protocol.config_state()
                result['stopped_by_signal'] = stopped
                result['cleanup_write_completion_only'] = 'No ACK/mode readback; unchanged RAM does not prove live motor mode or perceived stop'
    except Exception as exc:
        result['error'] = str(exc)
    finally:
        result['trace'] = audit.trace if audit else []
        directory = ROOT / 'evidence' / ('cap-ramp-probe-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
        directory.mkdir(parents=True)
        out = directory / 'result.json'
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        print(out)
        print(json.dumps({k: v for k, v in result.items() if k != 'trace'}, ensure_ascii=False, indent=2))
    return int('error' in result or bool(result['cleanup_errors']) or result.get('cleanup_unavailable_device_lost') is not None
               or result['ram_unchanged'] is not True)


if __name__ == '__main__':
    sys.exit(main())
