#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Pressure-input vendor selection on a synthetic sysfs tree. Offline; no device is opened."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import pressure_input as pi  # noqa: E402


def make_hidraw(root, name, usb_parent):
    """Create /root/<name>/device -> <usb_parent>/<name>-iface, with idVendor on the parent."""
    iface = usb_parent / (name + '-iface')
    iface.mkdir(parents=True, exist_ok=True)
    (root / name).mkdir(parents=True, exist_ok=True)
    os.symlink(iface, root / name / 'device')
    return '/dev/' + name


class SelectPhysicalVendor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.sys = self.base / 'sysfs'
        self.sys.mkdir()
        self.usb = self.base / 'usb'
        self.usb.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def usb_device(self, name):
        parent = self.usb / name
        parent.mkdir(parents=True, exist_ok=True)
        (parent / 'idVendor').write_text('37d7\n')
        (parent / 'idProduct').write_text('2502\n')
        return parent

    def test_interfaces_of_one_controller_count_once(self):
        parent = self.usb_device('3-5')
        paths = [make_hidraw(self.sys, n, parent) for n in ('hidraw7', 'hidraw8', 'hidraw9')]
        self.assertEqual(pi.select_physical_vendor(paths, str(self.sys)), '/dev/hidraw7')

    def test_two_different_controllers_are_still_refused(self):
        a = self.usb_device('3-5')
        b = self.usb_device('3-6')
        paths = [make_hidraw(self.sys, 'hidraw7', a), make_hidraw(self.sys, 'hidraw10', b)]
        with self.assertRaises(ValueError):
            pi.select_physical_vendor(paths, str(self.sys))

    def test_empty_candidate_list_is_refused(self):
        with self.assertRaises(ValueError):
            pi.select_physical_vendor([], str(self.sys))


if __name__ == '__main__':
    unittest.main()
