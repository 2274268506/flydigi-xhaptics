#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded experimental grip pulse for the locally identified SKU 153 only.

Requires an exact read-only snapshot and firmware/UUID/RAM match. This does not
modify upstream model allowlists or permit persistent configuration writes.
"""
import argparse
import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import struct
import sys
import time

from readonly_snapshot import ROOT, ReadOnly, allowed
from flydigi import gpa6
from controller_selection import open_verified_controller, identity_matches, identity_comparison, read_identity_ready
from session_errors import SessionError


class Volatile(ReadOnly):
    def __init__(self, ctrl, frames):
        super().__init__(ctrl)
        self.frames = frozenset(self.report_layout.wrap(f) for f in frames)
        self.admitted = False

    def send(self, report, **kwargs):
        if allowed(report):
            return super().send(report, **kwargs)
        if not self.admitted or bytes(report) not in self.frames or kwargs.get('wait') != 0:
            raise ValueError('Volatile transport rejected unplanned command')
        record = {'request_hex': bytes(report).hex(), 'monotonic_ns': time.monotonic_ns()}
        self.trace.append(record)
        try:
            self.ctrl.check_connected()
            reply = self.ctrl.send(report, **kwargs)
            record['transport_write_completed'] = True
            return reply
        except Exception as exc:
            record['error'] = str(exc)
            raise


def read_ram_verified(protocol, baseline, attempts=6, delay=2.0):
    """Read all baseline RAM blocks, retrying transient re-init mismatches.

    An abrupt unplug can leave the firmware/vendor app re-writing RAM 6 for a
    few seconds; retry a bounded number of times before refusing, so a genuine
    persistent change is still rejected.
    """
    changed = []
    for attempt in range(attempts):
        before = {key: protocol.read_ram(int(key)) for key in baseline['ram']}
        if all(data.hex() == baseline['ram'][key]['hex'] for key, data in before.items()):
            return before
        changed = [key for key, data in before.items() if data.hex() != baseline['ram'][key]['hex']]
        if attempt + 1 < attempts:
            time.sleep(delay)
    raise SessionError('motor_ram_mismatch', 'RAM differs from baseline (blocks ' + ', '.join(changed) +
                       '); output refused. Use the UI read-only comparison before confirming a new baseline.', blocks=changed)


def read_preflight_verified(ctrl, protocol, baseline, attempts=6, delay=2.0, accept_checksum_change=False):
    """Allow device configuration to settle, without admitting changed state."""
    observations = []
    for attempt in range(attempts):
        ctrl.check_connected()
        info, uid = read_identity_ready(protocol)
        state = list(protocol.config_state())
        checks = {'uuid_matches': uid == baseline['uid_before'],
                  'configuration_before': baseline['status_before'], 'configuration_current': state,
                  'identity': identity_comparison(info, baseline['info'])}
        observations.append(state)
        checks['configuration_observations'] = observations[:]
        if not identity_matches(info, baseline['info']) or not checks['uuid_matches']:
            return checks
        if accept_checksum_change or state == baseline['status_before']:
            return checks
        if attempt + 1 < attempts:
            time.sleep(delay)
    return checks


def read_ram_after(protocol, keys, attempts=4, delay=1.0):
    """Read the post-run RAM fingerprint with bounded retries.

    One malformed chunk reply after an otherwise clean 30 s cycle was observed
    to abort a long session. Structural read errors are retried a bounded
    number of times; a content change or a persistent error is still surfaced,
    so a real state change is never accepted.
    """
    last = None
    for attempt in range(attempts):
        try:
            return {key: protocol.read_ram(int(key)) for key in keys}
        except (gpa6.ProtocolError, OSError, ValueError) as exc:
            last = exc
            if attempt + 1 < attempts:
                time.sleep(delay)
    raise last


def cleanup_output(audit, ctrl, protocol, baseline, before, neutral, disable, restores, result):
    def connected():
        try:
            ctrl.check_connected()
            return True
        except OSError as exc:
            result['cleanup_unavailable_device_lost'] = str(exc)
            return False

    # A disconnected descriptor cannot reach a replugged controller. Never
    # reopen or replay an old session; record loss instead of retrying it.
    if not connected():
        return
    for frame in [neutral] * 3 + disable:
        try:
            audit.send(ctrl.report_layout.wrap(frame), wait=0)
        except Exception as exc:
            result['cleanup_errors'].append(str(exc))
            if not connected():
                return
        time.sleep(0.008)
    result['neutral_disable_finished_monotonic_ns'] = time.monotonic_ns()
    try:
        if not connected():
            return
        if protocol.uid() != baseline['uid_before']:
            raise ValueError('Device identity changed; refusing stale motor-mode replay')
        state = list(protocol.config_state())
        if state[0] != baseline['status_before'][0]:
            result['cleanup_state_rechecks'] = []
            for _ in range(3):
                time.sleep(.05)
                if not connected():
                    return
                if protocol.uid() != baseline['uid_before']:
                    raise ValueError('Device identity changed; refusing stale motor-mode replay')
                state = list(protocol.config_state())
                result['cleanup_state_rechecks'].append(state)
                if state[0] == baseline['status_before'][0]:
                    break
            if state[0] != baseline['status_before'][0]:
                if result.get('configuration_checks_ignored'):
                    result['runtime_replay_skipped'] = 'active slot changed'
                    return
                raise ValueError('Device/slot changed persistently; refusing stale motor-mode replay')
        # Replay only if every captured RAM block remains unchanged. A checksum
        # difference by itself is not evidence that the replay is stale.
        if read_ram_after(protocol, before.keys()) != before:
            if result.get('configuration_checks_ignored'):
                result['runtime_replay_skipped'] = 'RAM changed'
                return
            raise ValueError('RAM changed; refusing stale motor-mode replay')
        if protocol.uid() != baseline['uid_before'] or list(protocol.config_state())[0] != baseline['status_before'][0]:
            if result.get('configuration_checks_ignored') and protocol.uid() == baseline['uid_before']:
                result['runtime_replay_skipped'] = 'slot changed during cleanup'
                return
            raise ValueError('Device/slot changed during RAM check; refusing stale motor-mode replay')
        for frame in restores:
            audit.send(ctrl.report_layout.wrap(frame), wait=0)
        result['runtime_replay_writes_completed'] = True
    except Exception as exc:
        result['cleanup_errors'].append(str(exc))


def planned_frames(mapping, side, triggers=False, trigger_params='0040'):
    # Neutral trigger column, independent low-amplitude grip channels only.
    # ``triggers=True`` enables the firmware trigger route (0x53 target 2 mode 3);
    # without it the 0x57 trigger column is ignored by the device.
    if triggers and trigger_params not in ('0040', '0640'):
        raise ValueError('trigger params must be 0040 or 0640')
    neutral = gpa6.waveform([0] * 8, [0] * 8, [0] * 8, selector=3)
    trigger_enable = ('010203' + trigger_params) if triggers else '010200'
    setup = [gpa6.frame(0x53, bytes.fromhex(x)) for x in (trigger_enable, '0112024000')]
    disable = [gpa6.frame(0x53, bytes.fromhex(x)) for x in ('010200', '011200')]
    restores = [gpa6.frame(0x53, bytes((1, target, mode)) + params)
                for target, mode, params in gpa6.motor_restore(mapping)]
    pulses = []
    for start in range(0, 256, 8):
        signal_samples = [0.06 * math.sin(2 * math.pi * 80 * (start + i) / 1000) for i in range(8)]
        left = signal_samples if side in ('left', 'both') else [0] * 8
        right = signal_samples if side in ('right', 'both') else [0] * 8
        pulses.append(gpa6.waveform([0] * 8, left, right, selector=3))
    assert all(max(abs(b - 128) for b in f[5:29]) <= 8 for f in pulses)
    return setup, pulses, neutral, disable, restores


def motor_file_frames(path, side):
    """Load at most 6.5s of renderer output, preserving stereo and capping peak.

    f32le stereo at 1 kHz is the pinned renderer's output contract. This is
    bounded offline delivery, not a general streaming or audio-device API.
    """
    if not 8 <= path.stat().st_size <= 6500 * 8 or path.stat().st_size % 8:
        raise ValueError('Expected 1..6500 stereo float32 motor frames')
    raw = path.read_bytes()
    values = [x[0] for x in struct.iter_unpack('<f', raw)]
    if any(not math.isfinite(v) or abs(v) > 1 for v in values):
        raise ValueError('Motor file must contain finite limited samples within +/-1')
    peak = max(map(abs, values))
    if peak == 0:
        raise ValueError('Motor file is silent; refusing to start a pointless output session')
    scale = min(1.0, 0.06 / peak)
    count = len(values) // 2
    left = [values[i * 2] * scale if side in ('left', 'both') else 0 for i in range(count)]
    right = [values[i * 2 + 1] * scale if side in ('right', 'both') else 0 for i in range(count)]
    frames = [gpa6.waveform([0] * 8, left[i:i + 8], right[i:i + 8], selector=3)
              for i in range(0, count, 8)]
    if not all(max(abs(b - 128) for b in f[5:29]) <= 8 for f in frames):
        raise ValueError('Encoded motor amplitude exceeds experimental bound')
    return frames, {'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest(),
                    'assumed_sample_rate': 1000, 'source_frames': count,
                    'padding_frames': len(frames) * 8 - count, 'source_peak': peak,
                    'scale': scale, 'output_peak': peak * scale}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', required=True, type=Path)
    parser.add_argument('--side', choices=['left', 'right', 'both'], default='left')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--motor-file', type=Path, help='Pinned renderer stereo 1kHz f32le; peak capped at 0.06')
    source.add_argument('--repeat', type=int, default=1, help='Repeat the pulse 1..20 times for bounded stop testing')
    parser.add_argument('--run', action='store_true', help='Actually send the bounded pulse; otherwise print plan only')
    args = parser.parse_args()
    if os.environ.get('FLYDIGI_MOCK_BUS'):
        parser.error('Hardware probe refuses FLYDIGI_MOCK_BUS; no device opened')
    baseline = json.loads(args.baseline.read_text())
    info = baseline['info']
    if not baseline.get('consistent') or info['device_type'] != 153 or info['features_raw'] != 0x9f or info['firmware'][0] != 0x9086:
        raise SystemExit('Baseline is not the locally identified SKU153 / 9.0.8.6 / 0x9f; output refused')
    setup, pulses, neutral, disable, restores = planned_frames(bytes.fromhex(baseline['ram']['6']['hex']), args.side)
    if not 1 <= args.repeat <= 20:
        parser.error('--repeat must be 1..20')
    file_info = None
    if args.motor_file:
        pulses, file_info = motor_file_frames(args.motor_file, args.side)
    else:
        pulses *= args.repeat
    duration = len(pulses) * 0.008
    print(f"EXPERIMENTAL: {args.side} grip, peak <=0.06, {duration:.3f}s; trigger waveform disabled", flush=True)
    if not args.run:
        print('Plan only. No controller opened. Use --run to execute.')
        return 0
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    result = {'classification': 'local-hardware-output-transport; sensation requires user observation',
              'side': args.side, 'planned_duration_ms': duration * 1000, 'frequency_hz': None if file_info else 80, 'amplitude_cap': 0.06,
              'trigger_waveform_enabled': False, 'pulse_reports_sent': 0,
              'baseline': str(args.baseline), 'motor_file': file_info,
              'cleanup_errors': [], 'ram_unchanged': None}
    audit = None
    try:
        with open_verified_controller(baseline) as ctrl:
            result['resolved_device'] = ctrl.path
            audit = Volatile(ctrl, setup + pulses + [neutral] + disable + restores)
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
                    # No metadata reads during waveform delivery.
                    started = time.monotonic()
                    result['stream_start_monotonic_ns'] = time.monotonic_ns()
                    result['max_host_lateness_ms'] = 0
                    print('STREAM_BEGIN', flush=True)
                    for i, frame in enumerate(pulses):
                        if stopped:
                            break
                        remaining = started + i * 0.008 - time.monotonic()
                        if remaining > 0:
                            time.sleep(remaining)
                        if stopped:
                            break
                        late = time.monotonic() - (started + i * 0.008)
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
                result['cleanup_write_completion_only'] = 'No ACK/mode readback; unchanged RAM does not prove live motor mode or perceived stop'
    except Exception as exc:
        result['error'] = str(exc)
    finally:
        result['trace'] = audit.trace if audit else []
        directory = ROOT / 'evidence' / ('grip-probe-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
        directory.mkdir(parents=True)
        out = directory / 'result.json'
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        print(out)
        print(json.dumps({k: v for k, v in result.items() if k != 'trace'}, ensure_ascii=False, indent=2))
    return int('error' in result or bool(result['cleanup_errors']) or result.get('cleanup_unavailable_device_lost') is not None or result['ram_unchanged'] is not True)


if __name__ == '__main__':
    sys.exit(main())
