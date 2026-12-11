# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure helpers for the read-only controller report; no device access required."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from check_controller import _bits, decode_axes, sdl_sensors


class Helpers(unittest.TestCase):
    def test_bits_combines_64bit_words(self):
        self.assertEqual(_bits('1'), 1)
        self.assertEqual(_bits('1 2'), 1 | (2 << 64))
        self.assertEqual(_bits(''), 0)
        # word 4 contributes global bits 256..319
        self.assertTrue(_bits('0 0 0 0 1') & (1 << 256))
        self.assertFalse(_bits('0 0 0 0 1') & (1 << 64))

    def test_decode_axes_common_gamepad(self):
        # ABS_X(0),ABS_Y(1),ABS_Z(2),ABS_RX(3),ABS_RY(4),ABS_RZ(5),HAT0X(16),HAT0Y(17)
        value = sum(1 << code for code in (0, 1, 2, 3, 4, 5, 16, 17))
        self.assertEqual(decode_axes(value),
                         ['ABS_X', 'ABS_Y', 'ABS_Z', 'ABS_RX', 'ABS_RY', 'ABS_RZ', 'ABS_HAT0X', 'ABS_HAT0Y'])
        self.assertEqual(decode_axes(0), [])

    def test_sdl_sensors_returns_mapping_even_without_device(self):
        result = sdl_sensors()
        self.assertIn('available', result)
        if result['available']:
            self.assertIn('controllers', result)
            for controller in result['controllers']:
                self.assertIn('gyro', controller)


if __name__ == '__main__':
    unittest.main()
