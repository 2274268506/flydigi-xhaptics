#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only GPA6 snapshot, including unknown SKUs; no model write gates changed.

Uses the pinned OpenFlydigi read codecs. The wrapper permits only identity,
UUID, version, active-slot queries and QUERY/READ_RAM subcommands.
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'reference/openflydigi'))
if os.name != "nt":
    from flydigi import device
from flydigi import gpa6  # noqa: E402


def allowed(report):
    if len(report) != 33 or report[:3] != bytes.fromhex('005aa5'):
        return False
    frame = report[1:]
    if frame[31] != sum(frame[2:31]) & 255:
        return False
    command = frame[2]
    if command in (1, 4, 7, 0xa1):
        return frame[3] == 2 and not any(frame[4:31])
    if command == 0xa3:
        # Only known QUERY_RAM / READ_RAM payload shapes and RAM IDs.
        if frame[5] not in (1, 4, 5, 6):
            return False
        if frame[4] == 1:
            return frame[3] == 4 and not any(frame[6:31])
        if frame[4] == 0:
            return frame[3] == 6 and frame[7] == 16 and not any(frame[8:31])
    return False


class ReadOnly:
    dialect = 'gpa6'

    def __init__(self, ctrl):
        self.ctrl = ctrl
        self.report_layout = ctrl.report_layout
        self.trace = []

    def claim(self):
        return self.ctrl.claim()

    def send(self, report, **kwargs):
        if not allowed(report):
            raise ValueError('Read-only transport rejected command or payload')
        record = {'request_hex': bytes(report).hex()}
        self.trace.append(record)
        try:
            replies = self.ctrl.send(report, **kwargs)
            record['replies_hex'] = [bytes(r).hex() for r in replies]
            return replies
        except Exception as exc:
            record['error'] = str(exc)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--device', default='/dev/hidraw2')
    args = parser.parse_args()
    if os.environ.get('FLYDIGI_MOCK_BUS'):
        parser.error('Hardware evidence tool refuses FLYDIGI_MOCK_BUS; no queries sent')
    # Check exact metadata before opening, instead of trusting a reused node.
    name = Path(args.device).name
    event = Path('/sys/class/hidraw', name, 'device/uevent').read_text()
    desc = Path('/sys/class/hidraw', name, 'device/report_descriptor').read_bytes()
    if 'HID_ID=0003:000037D7:00002502' not in event or desc.hex() != '06a0ff0901a1010903150026ff007508952081020905150026ff00750895209102c0':
        raise SystemExit('Wrong USB identity or vendor report descriptor; no device query sent')
    result = {'classification': 'local-hardware-read-only', 'device': args.device,
              'utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
              'openflydigi_revision': '585ddf88bcc19ed308b9cbb91f921e225b8828dc',
              'motor_commands_sent': 0, 'configuration_write_commands_sent': 0, 'ram': {}}
    audit = None
    try:
        with device.Controller(args.device) as ctrl:
            audit = ReadOnly(ctrl)
            protocol = gpa6.Protocol(audit)
            with ctrl.claim():
                result['info'] = protocol.info()
                result['uid_before'] = protocol.uid()
                result['versions'] = protocol.versions()
                result['status_before'] = protocol.config_state()
                for ram_id in (1, 4, 5, 6):
                    data = protocol.read_ram(ram_id)
                    result['ram'][str(ram_id)] = {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(), 'hex': data.hex()}
                result['status_after'] = protocol.config_state()
                result['uid_after'] = protocol.uid()
                if result['status_before'] != result['status_after'] or result['uid_before'] != result['uid_after']:
                    raise ValueError('Device or slot fingerprints changed during snapshot')
                result['consistent'] = True
    except Exception as exc:
        result['error'] = str(exc)
    finally:
        result['trace'] = audit.trace if audit else []
        directory = ROOT / 'evidence' / ('readonly-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
        directory.mkdir(parents=True)
        output = directory / 'snapshot.json'
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        print(output)
        print(json.dumps({k: result[k] for k in ('info', 'versions', 'consistent', 'error') if k in result}, ensure_ascii=False, indent=2))
    return 1 if 'error' in result else 0


if __name__ == '__main__':
    raise SystemExit(main())
