#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read only the physical controller's evdev events; never grabs or writes.

This establishes Linux input observations, not game acceptance or virtual-pad
forwarding. SYN_DROPPED is reported as an incomplete capture.
"""
import argparse
import datetime
import fcntl
import json
import os
from pathlib import Path
import select
import struct
import time
from controller_selection import candidates

ROOT = Path(__file__).resolve().parents[1]
EVENT = struct.Struct('@llHHi')


def usb_parent(path):
    resolved = path.resolve()
    return next((p for p in (resolved, *resolved.parents) if (p / 'idVendor').exists()), None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=int, default=15, choices=range(1, 21))
    parser.add_argument('--device', help='Optional vendor hidraw selector; otherwise require one matching interface')
    args = parser.parse_args()
    found = candidates()
    if args.device:
        found = [p for p in found if p == args.device]
    if len(found) != 1:
        parser.error('Expected one matching vendor interface; select --device when needed')
    vendor = Path('/sys/class/hidraw', Path(found[0]).name, 'device')
    parent = usb_parent(vendor)
    if parent is None or (parent / 'idVendor').read_text().strip() != '37d7' or (parent / 'idProduct').read_text().strip() != '2502':
        parser.error('Expected local physical 37d7:2502 vendor interface')
    matches = []
    for event in Path('/sys/class/input').glob('event*'):
        d = event / 'device'
        if usb_parent(d) == parent and int((d / 'capabilities/abs').read_text().strip(), 16):
            matches.append(event)
    if len(matches) != 1:
        parser.error('Expected exactly one physical absolute-axis event node')
    path = Path('/dev/input') / matches[0].name
    result = {'classification': 'local physical evdev read; not game acceptance',
              'device': str(path), 'name': (matches[0] / 'device/name').read_text().strip(),
              'grabbed': False, 'write_access_used': False, 'duration_seconds': args.seconds,
              'axes': {}, 'buttons_pressed': [], 'syn_dropped': 0, 'syn_reports': 0,
              'simultaneous_LT_RT_over_half': False, 'events': []}
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        for code in range(6):
            raw = bytearray(24)
            fcntl.ioctl(fd, 0x80184540 + code, raw, True)
            value, low, high, fuzz, flat, resolution = struct.unpack('@6i', raw)
            result['axes'][str(code)] = {'initial': value, 'min': low, 'max': high,
                                        'observed_min': value, 'observed_max': value}
        state = {int(code): item['initial'] for code, item in result['axes'].items()}
        buttons = set()
        started = time.monotonic()
        print(f"INPUT_CAPTURE_BEGIN {path} {args.seconds}s (no grab, no writes)", flush=True)
        while time.monotonic() - started < args.seconds:
            if not select.select([fd], [], [], 0.1)[0]:
                continue
            raw = os.read(fd, EVENT.size * 64)
            if not raw:
                raise OSError('Input device disconnected')
            if len(raw) % EVENT.size:
                raise ValueError('Partial evdev event')
            for sec, usec, kind, code, value in EVENT.iter_unpack(raw):
                result['events'].append({'t': sec + usec / 1e6, 'type': kind, 'code': code, 'value': value})
                if kind == 3 and code in state:
                    state[code] = value
                    axis = result['axes'][str(code)]
                    axis['observed_min'] = min(axis['observed_min'], value)
                    axis['observed_max'] = max(axis['observed_max'], value)
                elif kind == 1 and value == 1:
                    buttons.add(code)
                elif kind == 0 and code == 3:
                    result['syn_dropped'] += 1
                elif kind == 0 and code == 0:
                    result['syn_reports'] += 1
                    # The selected physical xpad node exposes ABS_Z/RZ as LT/RT.
                    triggers = [result['axes'][str(c)] for c in (2, 5)]
                    if all(state[c] > (a['min'] + a['max']) / 2 for c, a in zip((2, 5), triggers)):
                        result['simultaneous_LT_RT_over_half'] = True
        result['buttons_pressed'] = sorted(buttons)
        result['complete'] = result['syn_dropped'] == 0
    except Exception as exc:
        result['error'] = str(exc)
    finally:
        os.close(fd)
        out = ROOT / 'evidence' / ('input-check-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
        out.mkdir(parents=True)
        (out / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        print(out)
        print(json.dumps({k: v for k, v in result.items() if k != 'events'}, ensure_ascii=False, indent=2))
    return int('error' in result or result['syn_dropped'] > 0)


if __name__ == '__main__':
    raise SystemExit(main())
