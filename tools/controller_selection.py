#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Resolve the saved UUID on startup only; no output and no hot reconnect.

sysfs names are candidates, not identity. Recheck the open hidraw fd with kernel
ioctls before sending only GetInfo/UUID through the read-only transport.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import struct
import time

from readonly_snapshot import ReadOnly
if os.name != "nt":
    import fcntl
    from flydigi import device
from flydigi import gpa6

DESCRIPTOR = bytes.fromhex('06a0ff0901a1010903150026ff007508952081020905150026ff00750895209102c0')


def identity_comparison(current, baseline):
    result = {}
    for key in ('device_type', 'features_raw', 'firmware', 'connection_mode'):
        before, after = baseline[key], current[key]
        if key == 'firmware':
            before, after = list(before), list(after)
        result[key] = {'before': before, 'current': after, 'matches': before == after}
    return result


def identity_matches(current, baseline):
    return all(item['matches'] for item in identity_comparison(current, baseline).values())


def candidates():
    found = []
    for path in sorted(Path('/sys/class/hidraw').glob('*')):
        try:
            if ('HID_ID=0003:000037D7:00002502' in (path / 'device/uevent').read_text()
                    and (path / 'device/report_descriptor').read_bytes() == DESCRIPTOR):
                found.append(str(Path('/dev') / path.name))
        except OSError:
            continue
    return found


def check_open_fd(ctrl):
    raw = bytearray(8)
    fcntl.ioctl(ctrl.fd, 0x80084803, raw, True)  # HIDIOCGRAWINFO
    bus, vendor, product = struct.unpack('@IHH', raw)
    if (bus, vendor, product) != (3, 0x37d7, 0x2502):
        raise ValueError('Open hidraw fd is not the expected physical USB family')
    length = bytearray(4)
    fcntl.ioctl(ctrl.fd, 0x80044801, length, True)  # HIDIOCGRDESCSIZE
    size = struct.unpack('@I', length)[0]
    if size != len(DESCRIPTOR):
        raise ValueError('Open HID descriptor length changed')
    descriptor = bytearray(4100)
    struct.pack_into('@I', descriptor, 0, size)
    fcntl.ioctl(ctrl.fd, 0x90044802, descriptor, True)  # HIDIOCGRDESC
    if bytes(descriptor[4:4 + size]) != DESCRIPTOR:
        raise ValueError('Open HID descriptor no longer matches the vendor interface')


def physical_device(path):
    """USB physical device id (for example '3-5') from sysfs; never opens the node."""
    import re
    real = os.path.realpath('/sys/class/hidraw/%s/device' % os.path.basename(str(path)))
    match = re.search(r'/(\d+-\d+(?:\.\d+)*)/', real + '/')
    return match.group(1) if match else None


def choose_identity(observations, baseline):
    # Several HID interfaces of one physical controller report the same UUID.
    # Count physical devices, not interfaces; the output interface is still
    # validated by check_open_fd before any write.
    same_uuid = [o for o in observations if o['uuid'] == baseline['uid_before']]
    # If two probe records claim the same path, they do not prove two physical
    # devices. Reject duplicate paths explicitly instead of silently collapsing
    # them into one set entry; one real device may still expose several paths.
    paths = [o['path'] for o in same_uuid]
    if len(paths) != len(set(paths)):
        raise ValueError('Saved UUID is absent or ambiguous; duplicate interface observations; no output permitted')
    devices = {o.get('physical') or o['path'] for o in same_uuid}
    if len(devices) != 1:
        raise ValueError('Saved UUID is absent or ambiguous; no output permitted')
    selected = sorted(same_uuid, key=lambda o: o['path'])[0]
    if not identity_matches(selected['info'], baseline['info']):
        raise ValueError('Saved UUID has changed model, capabilities, firmware or connection mode')
    return selected['path']


def read_identity_ready(protocol, attempts=3, delay=.2):
    """Retry only read-only identity timeouts; never accept a different identity."""
    for attempt in range(attempts):
        try:
            return protocol.info(), protocol.uid()
        except gpa6.ReplyTimeout:
            if attempt + 1 == attempts:
                raise
            time.sleep(delay)


def inspect(ctrl):
    check_open_fd(ctrl)
    protocol = gpa6.Protocol(ReadOnly(ctrl))
    info, uuid = read_identity_ready(protocol)
    return {'path': ctrl.path, 'physical': physical_device(ctrl.path),
            'info': info, 'uuid': uuid}


@contextmanager
def open_verified_controller(baseline):
    observations = []
    failures = []
    for path in candidates():
        try:
            with device.Controller(path) as ctrl:
                with ctrl.claim():
                    observations.append(inspect(ctrl))
        except (OSError, ValueError, device.DeviceBusy) as exc:
            failures.append(path + ': ' + str(exc))
    try:
        selected = choose_identity(observations, baseline)
    except ValueError as exc:
        raise ValueError(str(exc) + ('; read-only probe failures: ' + '; '.join(failures) if failures else '')) from exc
    # Enumeration and reopen are not a transaction. Recheck the actual fd and
    # UUID again while holding the same cooperative lock as the output owner.
    with device.Controller(selected) as ctrl:
        with ctrl.claim():
            if choose_identity([inspect(ctrl)], baseline) != selected:
                raise ValueError('Controller changed before session open')
            yield ctrl
