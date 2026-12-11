#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Collect host metadata; --identify additionally sends ONE read-only GetInfo.

No motor output, grabs, service stops, driver changes, or audio playback.
Run in a normal desktop terminal when the agent sandbox hides devices/sockets.
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError as exc:
        return {"error": str(exc)}


def command(args, timeout=8):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return {"returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"error": str(exc)}


def node(path):
    return {"path": str(path), "visible": path.exists(),
            "readable": os.access(path, os.R_OK), "writable": os.access(path, os.W_OK)}


def collect(connection):
    result = {"schema": 1, "utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "scope": "current-process-view; may be sandboxed, not proof of desktop access",
              "kernel": os.uname().release, "os_release": read('/etc/os-release'),
              "uid": os.getuid(), "groups": os.getgroups(),
              "connection_user_report": connection, "connection_inferred_from_usb": False,
              "firmware_from_usb_bcdDevice": False,
              "usb": [], "hidraw": [], "input": [],
              "tools": {x: shutil.which(x) for x in ['cmake', 'ninja', 'c++', 'go', 'pw-record', 'pw-dump', 'wpctl']},
              "special_nodes": [node(Path('/dev') / x) for x in ['uhid', 'uinput']]}
    for p in sorted(Path('/sys/bus/usb/devices').glob('*')):
        if read(p / 'idVendor') != '37d7' or read(p / 'idProduct') != '2502':
            continue
        result['usb'].append({"sysfs": str(p.resolve()), **{k: read(p / k) for k in
            ['idVendor', 'idProduct', 'product', 'manufacturer', 'bcdDevice', 'speed']},
            "interfaces": [{"sysfs": str(i), "class": read(i / 'bInterfaceClass'),
                            "number": read(i / 'bInterfaceNumber'),
                            "driver": str((i / 'driver').resolve()) if (i / 'driver').exists() else None}
                           for i in sorted(p.glob('*:*'))]})
    for p in sorted(Path('/sys/class/hidraw').glob('*')):
        event = read(p / 'device/uevent')
        if not isinstance(event, str) or 'HID_ID=0003:000037D7:00002502' not in event:
            continue
        d = {"sysfs": str(p.resolve()), "uevent": event, "node": node(Path('/dev') / p.name)}
        try:
            desc = (p / 'device/report_descriptor').read_bytes()
            d.update(descriptor_hex=desc.hex(), descriptor_sha256=hashlib.sha256(desc).hexdigest())
        except OSError as exc:
            d['descriptor_error'] = str(exc)
        result['hidraw'].append(d)
    for p in sorted(Path('/sys/class/input').glob('event*')):
        if read(p / 'device/id/vendor') != '37d7' or read(p / 'device/id/product') != '2502':
            continue
        result['input'].append({"sysfs": str(p.resolve()), "node": node(Path('/dev/input') / p.name),
            "name": read(p / 'device/name'), "abs_bits": read(p / 'device/capabilities/abs'),
            "ff_bits": read(p / 'device/capabilities/ff')})
    result['pipewire_services'] = command(['systemctl', '--user', 'is-active', 'pipewire', 'pipewire-pulse', 'wireplumber'])
    dump = command(['pw-dump'])
    if dump.get('returncode') == 0:
        try:
            objects = json.loads(dump['stdout'])
            result['audio_playback_streams'] = [
                {"object_id": x.get('id'), **{k: x.get('info', {}).get('props', {}).get(k) for k in
                 ['object.serial', 'application.name', 'application.process.id', 'node.name', 'media.name', 'media.class']}}
                for x in objects if x.get('info', {}).get('props', {}).get('media.class') == 'Stream/Output/Audio']
        except (ValueError, TypeError) as exc:
            result['pipewire_error'] = str(exc)
    else:
        result['pipewire_error'] = dump
    result['process_scan_scope'] = 'current /proc namespace only; absence does not prove no host service'
    result['possible_controller_services'] = []
    for p in Path('/proc').glob('[0-9]*'):
        name = read(p / 'comm')
        if isinstance(name, str) and any(x in name.lower() for x in ['apexsense', 'flydigi', 'haptic', 'steam']):
            result['possible_controller_services'].append({"pid": p.name, "name": name})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--connection', choices=['usb-cable', 'receiver', 'unknown'], default='unknown')
    parser.add_argument('--identify', action='store_true', help='Send one read-only GetInfo after closing other controller services')
    parser.add_argument('--device', help='Optional /dev/hidrawN selection; VID/PID and descriptor still checked')
    args = parser.parse_args()
    report = collect(args.connection)
    if args.identify:
        probe = ROOT / 'build/native/apex6-inspect'
        cmd = [str(probe)] + (['--device', args.device] if args.device else [])
        report['identity_query'] = command(cmd)
        try:
            report['identity_query']['parsed'] = json.loads(report['identity_query'].get('stdout', ''))
        except ValueError:
            pass
    directory = ROOT / 'evidence' / ('host-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
    directory.mkdir(parents=True)
    output = directory / 'diagnostic.json'
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(output)
    print(f"USB matches: {len(report['usb'])}; HID interfaces: {len(report['hidraw'])}; input nodes: {len(report['input'])}")
    if args.identify:
        print(json.dumps(report['identity_query'], ensure_ascii=False, indent=2))
        return 0 if report['identity_query'].get('returncode') == 0 else 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
