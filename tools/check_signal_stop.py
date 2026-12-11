#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Send SIGTERM to a bounded grip probe or capture-only live worker.

Runs one output owner, never sends SIGKILL, preserves full child output.
"""
import argparse
import datetime
import json
import math
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--serial', type=int, help='Test real PipeWire capture-only instead of hardware pulse')
    parser.add_argument('--moonlight-current', action='store_true', help='Resolve the current unique Moonlight playback serial at launch')
    parser.add_argument('--preset', type=Path)
    parser.add_argument('--auto-gain', type=Path)
    parser.add_argument('--live-hardware', action='store_true', help='Use real live hardware output, not capture-only')
    parser.add_argument('--moonlight-rumble-off', action='store_true')
    parser.add_argument('--after-seconds', type=float, default=0.2)
    parser.add_argument('--wait-for-nonzero', action='store_true', help='Time SIGTERM from first encoded active hardware report; wait at most 30s')
    args = parser.parse_args()
    if args.moonlight_current:
        if args.serial is not None:
            parser.error('Use --serial or --moonlight-current, not both')
        from live_grip import playback_nodes
        streams = [n for n in playback_nodes() if n['app'] == 'Moonlight']
        if len(streams) != 1:
            parser.error('Expected exactly one current Moonlight playback stream')
        args.serial = streams[0]['serial']
        print('Resolved current Moonlight serial: ' + str(args.serial), flush=True)
    if not math.isfinite(args.after_seconds) or not 0.1 <= args.after_seconds <= 5:
        parser.error('--after-seconds must be within 0.1..5')
    if args.live_hardware and (args.serial is None or args.baseline is None or not args.moonlight_rumble_off):
        parser.error('--live-hardware requires --serial, --baseline and --moonlight-rumble-off')
    if args.wait_for_nonzero and not args.live_hardware:
        parser.error('--wait-for-nonzero requires --live-hardware')
    if args.serial is not None:
        if args.preset is None:
            parser.error('--serial requires --preset')
        cmd = [sys.executable, str(ROOT / 'tools/live_grip.py'), '--serial', str(args.serial),
               '--preset', str(args.preset), '--seconds', '10', '--label', 'Moonlight capture-only SIGTERM check']
        if args.auto_gain:
            cmd += ['--auto-gain', str(args.auto_gain)]
        if args.live_hardware:
            cmd += ['--baseline', str(args.baseline), '--gain', '0.3', '--moonlight-rumble-off', '--run']
            cmd[cmd.index('--label') + 1] = 'Moonlight live hardware SIGTERM check'
        if args.wait_for_nonzero:
            cmd[cmd.index('--seconds') + 1] = '30'
        marker = 'LIVE_STREAM_BEGIN'
        if args.wait_for_nonzero:
            marker = 'LIVE_NONZERO_BEGIN'
        prefix = ROOT / 'evidence/live-grip-'
    else:
        if args.baseline is None:
            parser.error('Hardware pulse test requires --baseline')
        cmd = [sys.executable, str(ROOT / 'tools/grip_probe.py'), '--baseline', str(args.baseline),
               '--side', 'left', '--repeat', '20', '--run']
        marker = 'STREAM_BEGIN'
        prefix = ROOT / 'evidence/grip-probe-'
    output = []
    report = {'classification': ('real Moonlight + DSP + physical grip SIGTERM check; perception separate' if args.live_hardware else 'real local PipeWire SIGTERM check; capture-only, no HID' if args.serial is not None else 'local-hardware SIGTERM stop test; perception recorded separately'),
              'baseline': str(args.baseline) if args.baseline is not None else None}
    child = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        for line in child.stdout:
            output.append(line)
            print(line, end='', flush=True)
            if line.strip() == marker:
                time.sleep(args.after_seconds)
                report['sigterm_monotonic_ns'] = time.monotonic_ns()
                child.send_signal(signal.SIGTERM)
                break
        rest, _ = child.communicate(timeout=15)
        output.append(rest)
        print(rest, end='')
        report['returncode'] = child.returncode
        paths = [Path(line.strip()) if line.strip().endswith('/result.json') else Path(line.strip()) / 'result.json'
                 for line in ''.join(output).splitlines() if line.startswith(str(prefix))]
        if len(paths) != 1:
            raise ValueError('No unambiguous child evidence path')
        result = json.loads(paths[0].read_text())
        report['child_evidence'] = str(paths[0])
        if args.live_hardware:
            report['passed_live_hardware_signal_check'] = (child.returncode == 0 and result.get('stop_reason') == 'signal'
                and 0 < result['reports_sent'] < (3750 if args.wait_for_nonzero else 1250)
                and result['nonzero_reports'] > 0 and result['ram_unchanged'] is True
                and not result['cleanup_errors'] and not result.get('cleanup_unavailable_device_lost'))
        elif args.serial is not None:
            report['passed_capture_signal_check'] = (child.returncode == 0 and result.get('stop_reason') == 'signal'
                and result['reports_sent'] == 0 and not result['trace'] and not result['cleanup_errors'])
        else:
            report['passed_transport_and_ram_checks'] = (child.returncode == 0 and result.get('stopped_by_signal') is True
                and 0 < result['pulse_reports_sent'] < 640 and result['ram_unchanged'] is True
                and not result['cleanup_errors'])
        if report.get('sigterm_monotonic_ns') and result.get('stream_end_monotonic_ns'):
            report['signal_to_loop_end_ms'] = (result['stream_end_monotonic_ns'] - report['sigterm_monotonic_ns']) / 1e6
        if report.get('sigterm_monotonic_ns') and result.get('neutral_disable_finished_monotonic_ns'):
            report['signal_to_neutral_disable_writes_finished_ms'] = (result['neutral_disable_finished_monotonic_ns'] - report['sigterm_monotonic_ns']) / 1e6
        report['timing_limit'] = 'Host timestamps only; not USB capture or measured mechanical stop latency'
    except Exception as exc:
        report['error'] = str(exc)
        if child.poll() is None:
            child.send_signal(signal.SIGTERM)
            try:
                rest, _ = child.communicate(timeout=15)
                output.append(rest)
            except subprocess.TimeoutExpired:
                report['cleanup_pending'] = True
    finally:
        out = ROOT / 'evidence' / ('signal-stop-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
        out.mkdir(parents=True)
        (out / 'stdout.log').write_text(''.join(output))
        (out / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        print(out)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if any(report.get(k) for k in ('passed_transport_and_ram_checks', 'passed_capture_signal_check', 'passed_live_hardware_signal_check')) else 1


if __name__ == '__main__':
    raise SystemExit(main())
