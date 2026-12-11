#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded trigger-column pulse for the locally identified SKU 153 only.

Sends a low-amplitude carrier on the 0x57 trigger column and neutral grips.
Independent of game/Moonlight audio, so trigger routing can be felt even when
the stream is silent. Requires an exact read-only snapshot and firmware/UUID/RAM
match. Default prints the plan; ``--run`` is required for hardware output.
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

from readonly_snapshot import ROOT
from grip_probe import Volatile, cleanup_output, identity_matches, planned_frames, read_ram_verified
from flydigi import gpa6
from controller_selection import open_verified_controller
from trigger_route import BOTH, LEFT, RIGHT, encode as trigger_encode, frame_allowed

ROUTES = {'left': LEFT, 'right': RIGHT, 'both': BOTH}


def pulse_frames(side, seconds, frequency_hz, amplitude, max_amplitude=0.06):
    """Return bare 32-byte 0x57 frames for a continuous trigger carrier."""
    if side not in ROUTES:
        raise ValueError('side must be left, right or both')
    if not math.isfinite(seconds) or not 0.1 <= seconds <= 2.0:
        raise ValueError('seconds must be finite and within 0.1..2.0')
    if not math.isfinite(frequency_hz) or not 20.0 <= frequency_hz <= 400.0:
        raise ValueError('frequency must be finite and within 20..400 Hz')
    if not math.isfinite(max_amplitude) or not 0.06 <= max_amplitude <= 0.2:
        raise ValueError('max_amplitude must be finite and within 0.06..0.2')
    if not math.isfinite(amplitude) or not 0.01 <= amplitude <= max_amplitude:
        raise ValueError('amplitude must be finite and within 0.01..max_amplitude')
    count = max(1, round(seconds / 0.008))
    route = ROUTES[side]
    step = 2.0 * math.pi * frequency_hz / 1000.0
    frames = []
    for report in range(count):
        samples = [amplitude * math.sin(step * (report * 8 + sample)) for sample in range(8)]
        frames.append(trigger_encode([(0.0, 0.0)] * 8, route, samples))
    return frames, count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', required=True, type=Path)
    parser.add_argument('--side', choices=tuple(ROUTES), default='both')
    parser.add_argument('--seconds', type=float, default=0.3)
    parser.add_argument('--frequency', type=float, default=80.0)
    parser.add_argument('--amplitude', type=float, default=0.06)
    parser.add_argument('--allow-high', action='store_true',
                        help='Explicitly allow the trigger cap up to 0.2; grips stay at 0.06')
    parser.add_argument('--trigger-param', choices=('00', '06'), default='00',
                        help='0x53 trigger enable second parameter: 00 (general) or 06 (Forza waveform path)')
    parser.add_argument('--run', action='store_true', help='Actually send the bounded pulse; otherwise print plan only')
    args = parser.parse_args()
    if os.environ.get('FLYDIGI_MOCK_BUS'):
        parser.error('Hardware probe refuses FLYDIGI_MOCK_BUS; no device opened')
    max_amplitude = 0.2 if args.allow_high else 0.06
    baseline_path = args.baseline if args.baseline.is_absolute() else ROOT / args.baseline
    baseline = json.loads(baseline_path.read_text())
    info = baseline['info']
    if not baseline.get('consistent') or info['device_type'] != 153 or info['features_raw'] != 0x9f or info['firmware'][0] != 0x9086:
        raise SystemExit('Baseline is not the locally identified SKU153 / 9.0.8.6 / 0x9f; output refused')
    try:
        pulses, count = pulse_frames(args.side, args.seconds, args.frequency, args.amplitude, max_amplitude)
    except ValueError as exc:
        parser.error(str(exc))
    for frame in pulses:
        if not frame_allowed(b'\0' + frame, trigger_cap=max_amplitude):
            raise SystemExit('Generated trigger frame failed strict admission; output refused')
    setup, _, neutral, disable, restores = planned_frames(
        bytes.fromhex(baseline['ram']['6']['hex']), 'both', triggers=True,
        trigger_params=args.trigger_param + '40')
    duration = count * 0.008
    print(f"EXPERIMENTAL: {args.side} trigger, route={ROUTES[args.side]}, "
          f"setup 0x53 param {args.trigger_param}40, "
          f"{args.frequency:g} Hz, amplitude <= {args.amplitude:g} (cap {max_amplitude:g}), "
          f"{duration:.3f}s; grips neutral", flush=True)
    if not args.run:
        print('Plan only. No controller opened. Use --run to execute.')
        return 0
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    result = {'classification': 'local-hardware trigger waveform; sensation requires user observation',
              'side': args.side, 'route': ROUTES[args.side], 'planned_duration_ms': duration * 1000,
              'frequency_hz': args.frequency, 'amplitude_cap': args.amplitude,
              'max_amplitude_cap': max_amplitude, 'high_amplitude_authorized': bool(args.allow_high),
              'trigger_setup_param': args.trigger_param + '40',
              'trigger_encoded_peak_delta': max(abs(frame[5 + 3 * i] - 128)
                                                for frame in pulses for i in range(8)),
              'trigger_encoded_peak_fraction': round(max(abs(frame[5 + 3 * i] - 128)
                                                         for frame in pulses for i in range(8)) / 127.5, 4),
              'grip_sample_cap': 0.06, 'trigger_waveform_enabled': True, 'grip_columns_neutral': True,
              'pulse_reports_sent': 0, 'baseline': str(baseline_path),
              'cleanup_errors': [], 'ram_unchanged': None}
    audit = None
    try:
        with open_verified_controller(baseline) as ctrl:
            result['resolved_device'] = ctrl.path
            audit = Volatile(ctrl, setup + [neutral] + pulses + disable + restores)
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
                    protocol.ctrl.send(ctrl.report_layout.wrap(neutral), wait=0)
                    # No metadata reads during waveform delivery.
                    started = time.monotonic()
                    result['stream_start_monotonic_ns'] = time.monotonic_ns()
                    result['max_host_lateness_ms'] = 0
                    print('STREAM_BEGIN', flush=True)
                    for index, frame in enumerate(pulses):
                        if stopped:
                            break
                        remaining = started + index * 0.008 - time.monotonic()
                        if remaining > 0:
                            time.sleep(remaining)
                        if stopped:
                            break
                        late = time.monotonic() - (started + index * 0.008)
                        result['max_host_lateness_ms'] = max(result['max_host_lateness_ms'], late * 1000)
                        if late > 0.024:
                            raise RuntimeError('Host scheduling more than 24ms late; aborting instead of replaying backlog')
                        protocol.ctrl.send(ctrl.report_layout.wrap(frame), wait=0)
                        result['pulse_reports_sent'] += 1
                    if not stopped:
                        remaining = started + duration - time.monotonic()
                        if remaining > 0:
                            time.sleep(remaining)
                    result['elapsed_ms'] = (time.monotonic() - started) * 1000
                    result['stream_end_monotonic_ns'] = time.monotonic_ns()
                finally:
                    cleanup_output(audit, ctrl, protocol, baseline, before, neutral, disable, restores, result)
                after = {key: protocol.read_ram(int(key)) for key in before}
                result['ram_unchanged'] = before == after
                result['config_state_after'] = protocol.config_state()
                result['stopped_by_signal'] = stopped
                result['cleanup_write_completion_only'] = ('No ACK/mode readback; unchanged RAM does not prove '
                                                           'live motor mode or perceived stop')
    except Exception as exc:
        result['error'] = str(exc)
    finally:
        result['trace'] = audit.trace if audit else []
        directory = ROOT / 'evidence' / ('trigger-probe-' + datetime.datetime.now(datetime.timezone.utc)
                                          .strftime('%Y%m%dT%H%M%S.%fZ'))
        directory.mkdir(parents=True)
        (directory / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        print(directory)
        print(json.dumps({k: v for k, v in result.items() if k != 'trace'}, ensure_ascii=False, indent=2))
    return int('error' in result or bool(result['cleanup_errors'])
               or result.get('cleanup_unavailable_device_lost') is not None or result['ram_unchanged'] is not True)


if __name__ == '__main__':
    sys.exit(main())
