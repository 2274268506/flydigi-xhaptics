#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Non-grabbing LT/RT travel reader on the physical controller's evdev node.

Never grabs, never writes, and never reads the virtual/game node: the event
node is resolved under the same USB parent as the verified vendor interface.
"""
import fcntl
import os
from pathlib import Path
import select
import struct

from controller_selection import candidates

EVENT = struct.Struct('@llHHi')
ABS_Z = 2
ABS_RZ = 5
EV_SYN = 0
EV_ABS = 3
SYN_DROPPED = 3


def usb_parent(path):
    resolved = Path(path).resolve()
    return next((parent for parent in (resolved, *resolved.parents) if (parent / 'idVendor').exists()), None)


def select_physical_vendor(paths, sysfs_root='/sys/class/hidraw'):
    """Pick one physical controller from its hidraw interfaces.

    One controller exposes several HID interfaces that share the same USB parent;
    they count once. Two different USB parents are still refused.
    """
    parents = {}
    for path in paths:
        vendor = Path(sysfs_root, Path(path).name, 'device')
        parent = usb_parent(vendor)
        if parent is not None:
            parents.setdefault(str(parent), []).append(path)
    if len(parents) != 1:
        raise ValueError('expected one matching vendor interface for pressure input')
    return sorted(next(iter(parents.values())))[0]


def physical_input_node(vendor_hidraw=None):
    found = candidates()
    if vendor_hidraw is not None:
        found = [path for path in found if path == str(vendor_hidraw)]
    if not found:
        raise ValueError('expected one matching vendor interface for pressure input')
    selected = select_physical_vendor(found)
    vendor = Path('/sys/class/hidraw', Path(selected).name, 'device')
    parent = usb_parent(vendor)
    if parent is None or (parent / 'idVendor').read_text().strip() != '37d7' \
            or (parent / 'idProduct').read_text().strip() != '2502':
        raise ValueError('pressure input is not under the local 37d7:2502 USB parent')
    matches = [event for event in Path('/sys/class/input').glob('event*')
               if usb_parent(event / 'device') == parent
               and int((event / 'device/capabilities/abs').read_text().strip(), 16)]
    if len(matches) != 1:
        raise ValueError('expected exactly one physical absolute-axis event node')
    return Path('/dev/input') / matches[0].name


class PressureReader:
    def __init__(self, vendor_hidraw=None):
        self.node = physical_input_node(vendor_hidraw)
        self.fd = os.open(self.node, os.O_RDONLY | os.O_NONBLOCK)
        self.ranges = {code: self._range(code) for code in (ABS_Z, ABS_RZ)}
        self.left = self._read_current(ABS_Z)
        self.right = self._read_current(ABS_RZ)
        self.events = 0
        self.syn_dropped = 0

    def _range(self, code):
        raw = bytearray(24)
        fcntl.ioctl(self.fd, 0x80184540 + code, raw, True)
        value, low, high, fuzz, flat, resolution = struct.unpack('@6i', raw)
        if high <= low:
            raise ValueError(f'absolute axis {code} has no usable range')
        return low, high

    def _scale(self, code, value):
        low, high = self.ranges[code]
        return max(0, min(255, round((value - low) * 255 / (high - low))))

    def _read_current(self, code):
        raw = bytearray(24)
        fcntl.ioctl(self.fd, 0x80184540 + code, raw, True)
        value = struct.unpack('@6i', raw)[0]
        return self._scale(code, value)

    def poll(self):
        """Drain pending events and return ``(left_travel, right_travel)``."""
        for _ in range(8):
            if not select.select([self.fd], [], [], 0)[0]:
                break
            raw = os.read(self.fd, EVENT.size * 64)
            if not raw:
                raise OSError('physical input node disconnected')
            if len(raw) % EVENT.size:
                raise ValueError('partial evdev event')
            for _, _, kind, code, value in EVENT.iter_unpack(raw):
                if kind == EV_SYN and code == SYN_DROPPED:
                    self.syn_dropped += 1
                    self.left = self._read_current(ABS_Z)
                    self.right = self._read_current(ABS_RZ)
                elif kind == EV_ABS and code in (ABS_Z, ABS_RZ):
                    if code == ABS_Z:
                        self.left = self._scale(code, value)
                    else:
                        self.right = self._scale(code, value)
                    self.events += 1
        return self.left, self.right

    def stats(self):
        return {'node': str(self.node), 'events': self.events,
                'syn_dropped': self.syn_dropped, 'grabbed': False}

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
